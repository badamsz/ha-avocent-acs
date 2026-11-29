"""Parsers for Avocent ACS 6000 CLI output.

The ACS 6000 CLI prints two kinds of output:

* tables, with a header row followed by a row of ``=`` runs that marks the
  column spans::

      Port Device Name               Profile Settings
      ==== ====== ================== ======= =========================
      1    ttyS1  ACS6048-0088664422 cas     9600_8N1_telnet-ssh_local

* key/value listings, either ``key: value`` or ``key = value``.

Everything here is pure Python so it can be unit tested without a device or
Home Assistant.
"""

from __future__ import annotations

import re
from typing import Any

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\r")
SEPARATOR_RE = re.compile(r"^\s*=+(\s+=+)*\s*$")
UPTIME_PART_RE = re.compile(
    r"(\d+)\s*(day|hour|hr|minute|min|second|sec)s?", re.IGNORECASE
)
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def strip_ansi(text: str) -> str:
    """Remove ANSI escapes, pager erase sequences, backspaces and CRs."""
    text = re.sub(r"\r[ \t]*\r", "", text)  # "\r      \r" pager erase
    while "\x08" in text:
        new = re.sub(r"[^\n\x08]\x08", "", text)
        if new == text:
            text = text.replace("\x08", "")
            break
        text = new
    return ANSI_RE.sub("", text)


def normalize_key(key: str) -> str:
    """Turn a CLI label into a snake_case key."""
    key = key.strip().lower()
    key = key.replace("#", " ").replace("%", " pct ")
    key = re.sub(r"\(([^)]*)\)", r" \1 ", key)
    key = re.sub(r"[^a-z0-9]+", "_", key)
    return key.strip("_")


def parse_table(text: str) -> list[dict[str, str]]:
    """Parse every ``=``-underlined table in ``text``.

    Column boundaries come from the separator row, so values that contain
    spaces still land in the right column. Rows from multiple tables in the
    same output are concatenated. Keys are normalized header names.
    """
    lines = strip_ansi(text).split("\n")
    rows: list[dict[str, str]] = []
    i = 0
    while i < len(lines):
        if i > 0 and SEPARATOR_RE.match(lines[i]) and lines[i - 1].strip():
            sep = lines[i]
            spans = [(m.start(), m.end()) for m in re.finditer(r"=+", sep)]
            starts = [s for s, _ in spans]
            header_line = lines[i - 1]
            headers = [
                normalize_key(v) or f"col{idx}"
                for idx, v in enumerate(_split_line(header_line, starts))
            ]
            i += 1
            while i < len(lines):
                line = lines[i]
                if not line.strip() or _looks_like_prompt(line):
                    break
                # A new table header directly below: let the outer loop see it.
                if i + 1 < len(lines) and SEPARATOR_RE.match(lines[i + 1]):
                    break
                rows.append(dict(zip(headers, _split_line(line, starts), strict=True)))
                i += 1
            continue
        i += 1
    return rows


def _split_line(line: str, starts: list[int]) -> list[str]:
    """Cut ``line`` at the column starts.

    If a value overruns into the next column (a boundary falls in the middle of
    a word), the boundary is pushed right to the next space so the word stays
    whole in the column it started in.
    """
    bounds = list(starts[1:])
    for n, b in enumerate(bounds):
        floor = bounds[n - 1] if n else 0
        b = max(b, floor)
        if 0 < b < len(line) and line[b - 1] != " " and line[b] != " ":
            nxt = line.find(" ", b)
            b = len(line) if nxt == -1 else nxt
        bounds[n] = b
    edges = [0, *bounds, len(line)]
    return [line[edges[k]:edges[k + 1]].strip() for k in range(len(starts))]


def parse_kv(text: str) -> dict[str, str]:
    """Parse ``key: value`` / ``key = value`` lines into a dict."""
    result: dict[str, str] = {}
    for raw in strip_ansi(text).split("\n"):
        line = raw.strip()
        if not line or _looks_like_prompt(line) or SEPARATOR_RE.match(line):
            continue
        match = re.match(r"^([^:=]+?)\s*[:=]\s*(.*)$", line)
        if not match:
            continue
        key = normalize_key(match.group(1))
        if key and key not in result:
            result[key] = match.group(2).strip()
    return result


def parse_ls(text: str) -> list[str]:
    """Parse ``ls`` output into child directory names (trailing ``/``)."""
    names: list[str] = []
    for raw in strip_ansi(text).split("\n"):
        for token in raw.split():
            if token.endswith("/") and len(token) > 1:
                names.append(token.rstrip("/"))
    return names


def parse_uptime(value: str | None) -> int | None:
    """Convert an uptime string to seconds.

    Handles ``12 days, 3 hours, 4 minutes, 5 seconds``, ``3d 04:05:06`` and
    ``04:05:06`` style values.
    """
    if not value:
        return None
    total = 0
    found = False
    for num, unit in UPTIME_PART_RE.findall(value):
        found = True
        n = int(num)
        u = unit.lower()
        if u.startswith("day"):
            total += n * 86400
        elif u.startswith(("hour", "hr")):
            total += n * 3600
        elif u.startswith("min"):
            total += n * 60
        else:
            total += n
    days_match = re.search(r"(\d+)\s*d\b", value)
    clock = re.search(r"(\d+):(\d{2})(?::(\d{2}))?", value)
    if clock and not found:
        found = True
        total += int(clock.group(1)) * 3600 + int(clock.group(2)) * 60
        total += int(clock.group(3) or 0)
        if days_match:
            total += int(days_match.group(1)) * 86400
    return total if found else None


def parse_number(value: Any) -> float | None:
    """Pull the first number out of a value like ``1.2 A`` or ``230W``."""
    if value is None:
        return None
    match = NUMBER_RE.search(str(value))
    return float(match.group()) if match else None


def is_error(text: str) -> bool:
    """Detect a CLI error response."""
    lowered = strip_ansi(text).lower()
    return any(
        marker in lowered
        for marker in (
            "error",
            "invalid",
            "not found",
            "unknown command",
            "command not found",
            "permission denied",
            "not allowed",
            "no such",
        )
    )


def _looks_like_prompt(line: str) -> bool:
    return line.rstrip().endswith("cli->")


# ---------------------------------------------------------------------------
# Higher-level interpreters for specific ACS views
# ---------------------------------------------------------------------------

ON_VALUES = {"on", "ok", "yes", "true", "enabled", "present", "powered", "good", "normal"}
OFF_VALUES = {"off", "no", "false", "disabled", "failed", "fail", "absent", "not present", "bad", "fault"}


def to_bool(value: str | None) -> bool | None:
    """Interpret an ACS on/off style value."""
    if value is None:
        return None
    v = value.strip().lower()
    if v in ON_VALUES:
        return True
    if v in OFF_VALUES:
        return False
    if v.startswith("on"):
        return True
    if v.startswith("off"):
        return False
    return None


def find_col(row: dict[str, str], *candidates: str) -> str | None:
    """Return the first column value whose key matches one of the candidates.

    Exact matches win; otherwise a key that starts with or contains the
    candidate is accepted.
    """
    for cand in candidates:
        if cand in row:
            return row[cand]
    for cand in candidates:
        for key, val in row.items():
            if key.startswith(cand) or cand in key:
                return val
    return None


def interpret_outlets(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Normalize an outlet table into dicts with number/name/state/locked."""
    outlets: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        number_raw = find_col(row, "outlet", "number", "outlet_number", "port", "col0")
        number = None
        if number_raw is not None:
            match = re.search(r"\d+", number_raw)
            if match:
                number = int(match.group())
        if number is None:
            number = idx
        name = find_col(row, "name", "outlet_name") or f"Outlet {number}"
        status = find_col(row, "status", "state", "power")
        lock = find_col(row, "lock", "locked")
        outlets.append(
            {
                "number": number,
                "name": name,
                "state": to_bool(status),
                "status_raw": status,
                "locked": _lock_state(lock),
                "current": parse_number(find_col(row, "current")),
                "power": parse_number(find_col(row, "power_w", "watts")),
                "raw": row,
            }
        )
    return outlets


def _lock_state(value: str | None) -> bool | None:
    if value is None or not value.strip():
        return None
    v = value.strip().lower()
    if v.startswith("unlock") or v in {"no", "off", "false", "-"}:
        return False
    if v.startswith("lock") or v in {"yes", "on", "true"}:
        return True
    return None


def interpret_pdu_row(row: dict[str, str]) -> dict[str, Any]:
    """Normalize a row of the ``/power_management/pdus`` table."""
    pdu_id = find_col(row, "pdu_id", "pdu", "id", "name", "col0") or ""
    readings: dict[str, float] = {}
    for key, val in row.items():
        num = parse_number(val)
        if num is None:
            continue
        if "current" in key or key.endswith("_a") or key == "a":
            readings.setdefault("current", num)
        elif "power" in key or key.endswith("_w") or key == "w":
            readings.setdefault("power", num)
        elif "volt" in key or key.endswith("_v"):
            readings.setdefault("voltage", num)
        elif "temp" in key:
            readings.setdefault("temperature", num)
        elif "energy" in key or "kwh" in key:
            readings.setdefault("energy", num)
    outlets_raw = find_col(row, "outlets", "number_of_outlets")
    return {
        "id": pdu_id.strip(),
        "port": find_col(row, "serial_port", "port"),
        "model": find_col(row, "model"),
        "vendor": find_col(row, "vendor", "manufacturer"),
        "outlet_count": int(parse_number(outlets_raw)) if parse_number(outlets_raw) else None,
        "readings": readings,
        "raw": row,
    }
