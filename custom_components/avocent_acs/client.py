"""Async SSH client for the Avocent ACS 6000 CLI.

Keeps one interactive SSH session open, drives the CLI by waiting for the
``cli->`` prompt after every command, and turns the output into Python data
with :mod:`.parsers`. No Home Assistant imports, so it can be used and tested
standalone.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import asyncssh

from . import parsers

_LOGGER = logging.getLogger(__name__)

CLI_PROMPT_RE = re.compile(r"cli->\s*$")
# "Are you sure you want to turn on the outlet(s)? (yes, no) : "
CONFIRM_RE = re.compile(r"\(\s*yes\s*[,/]\s*no\s*\)\s*:?\s*$", re.IGNORECASE)
# "--:- information cli->", "**:- / cli->", "--:#- [hosts] cli->" -> leaf name
PROMPT_LEAF_RE = re.compile(r"[-*]{2}:[#-]?-?\s+(?:\[[^\]]*\]\s+)?(\S+)\s+cli->\s*$")
SHELL_PROMPT_RE = re.compile(r"[$#]\s*$")
# Other CLIs that ship on the box (e.g. /usr/bin/CLI prints "cli>"), which
# don't speak the documented cd/show syntax.
OTHER_CLI_PROMPT_RE = re.compile(r"cli>\s*$")
CLI_COMMANDS = ("cli", "CLI")
PAGER_RE = re.compile(r"(--\s*more\s*--|\(more\)|press any key|<space>)", re.IGNORECASE)

LEGACY_KEX = (
    "curve25519-sha256",
    "curve25519-sha256@libssh.org",
    "ecdh-sha2-nistp256",
    "ecdh-sha2-nistp384",
    "diffie-hellman-group-exchange-sha256",
    "diffie-hellman-group14-sha256",
    "diffie-hellman-group14-sha1",
    "diffie-hellman-group-exchange-sha1",
    "diffie-hellman-group1-sha1",
)
LEGACY_HOST_KEY = (
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "rsa-sha2-512",
    "rsa-sha2-256",
    "ssh-rsa",
    "ssh-dss",
)
LEGACY_ENC = (
    "aes128-ctr",
    "aes192-ctr",
    "aes256-ctr",
    "aes128-gcm@openssh.com",
    "aes256-gcm@openssh.com",
    "aes128-cbc",
    "aes256-cbc",
    "3des-cbc",
)
LEGACY_MAC = (
    "hmac-sha2-256",
    "hmac-sha2-512",
    "hmac-sha1",
)

# Characters we refuse in identifiers we interpolate into CLI commands.
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


class AcsError(Exception):
    """Base error."""


class AcsConnectionError(AcsError):
    """Could not connect, or the session dropped."""


class AcsAuthError(AcsError):
    """Login rejected."""


class AcsHostKeyError(AcsError):
    """Host key did not match the pinned fingerprint."""


class AcsCommandError(AcsError):
    """The CLI rejected a command."""


@dataclass
class AcsData:
    """Snapshot of everything the integration polls."""

    system: dict[str, str] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    sessions: list[dict[str, str]] = field(default_factory=list)
    ports: dict[int, dict[str, Any]] = field(default_factory=dict)
    pdus: dict[str, dict[str, Any]] = field(default_factory=dict)


class AcsClient:
    """One persistent CLI session to an ACS 6000."""

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 22,
        *,
        fingerprint: str | None = None,
        legacy_algorithms: bool = False,
        command_timeout: float = 20.0,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self._password = password
        self.fingerprint = fingerprint
        self.legacy_algorithms = legacy_algorithms
        self.command_timeout = command_timeout
        self._conn: asyncssh.SSHClientConnection | None = None
        self._proc: asyncssh.SSHClientProcess | None = None
        self._lock = asyncio.Lock()
        self._cwd: str | None = None
        self._local_ip: str | None = None
        self._last_prompt: str = ""

    # ------------------------------------------------------------------ connect

    async def connect(self) -> str:
        """Open the SSH session and land at the CLI prompt.

        Returns the server host key fingerprint (SHA256) so callers can pin it.
        """
        await self.close()
        options: dict[str, Any] = {
            "username": self.username,
            "password": self._password,
            "known_hosts": None,  # we pin the fingerprint ourselves below
            "client_keys": None,
            "agent_path": None,
            "connect_timeout": 15,
            "keepalive_interval": 30,
        }
        if self.legacy_algorithms:
            options.update(
                kex_algs=list(LEGACY_KEX),
                server_host_key_algs=list(LEGACY_HOST_KEY),
                encryption_algs=list(LEGACY_ENC),
                mac_algs=list(LEGACY_MAC),
            )
        try:
            self._conn = await asyncssh.connect(self.host, self.port, **options)
        except asyncssh.PermissionDenied as err:
            raise AcsAuthError("Authentication failed") from err
        except (OSError, asyncssh.Error, asyncio.TimeoutError) as err:
            raise AcsConnectionError(f"Cannot connect to {self.host}: {err}") from err

        sock = self._conn.get_extra_info("sockname")
        self._local_ip = sock[0] if sock else None
        key = self._conn.get_server_host_key()
        seen = key.get_fingerprint("sha256") if key else ""
        if self.fingerprint and seen != self.fingerprint:
            self._conn.close()
            self._conn = None
            raise AcsHostKeyError(
                f"Host key changed for {self.host}: expected {self.fingerprint}, got {seen}"
            )

        try:
            self._proc = await self._conn.create_process(
                term_type="vt100", term_size=(250, 1000), encoding="utf-8"
            )
            banner = await self._read_until_prompt(allow_shell=True)
            if not CLI_PROMPT_RE.search(_last_line(banner)):
                await self._start_cli_from_shell(banner)
            await self._settle()
        except AcsConnectionError:
            await self.close()
            raise
        except (asyncssh.Error, OSError, asyncio.TimeoutError) as err:
            await self.close()
            raise AcsConnectionError(
                f"Could not reach the ACS CLI: {err or type(err).__name__}"
            ) from err
        self._cwd = "/"
        return seen

    async def _settle(self) -> None:
        """Let the CLI finish starting up, then sync on a fresh prompt.

        Right after login the CLI can print a second prompt or ring the bell,
        and keystrokes sent too early may be dropped. Wait for output to go
        quiet, then send an empty line and wait for the prompt it produces.
        """
        assert self._proc is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        while loop.time() < deadline:
            try:
                more = await asyncio.wait_for(self._proc.stdout.read(65536), 0.7)
            except asyncio.TimeoutError:
                break
            if not more:
                raise AcsConnectionError("Session closed by ACS")
        self._proc.stdin.write("\n")
        await self._read_until_prompt()

    async def _start_cli_from_shell(self, banner: str) -> None:
        """Logged in to a Linux shell (e.g. root): launch the ACS CLI."""
        assert self._proc is not None
        if not SHELL_PROMPT_RE.search(_last_line(banner)):
            raise AcsConnectionError(
                f"Unrecognized prompt after login: {_last_line(banner)[-80:]!r}"
            )
        tried: list[str] = []
        for cmd in CLI_COMMANDS:
            _LOGGER.debug("At shell prompt, starting %s", cmd)
            self._proc.stdin.write(cmd + "\n")
            out = await self._read_until_prompt(allow_shell=True, allow_other_cli=True)
            last = _last_line(out)
            if CLI_PROMPT_RE.search(last):
                return
            if OTHER_CLI_PROMPT_RE.search(last):
                # Wrong CLI: leave it ("quit") and try the next one.
                tried.append(f"{cmd} -> {last.strip()!r}")
                self._proc.stdin.write("quit\n")
                try:
                    await self._read_until_prompt(allow_shell=True)
                except asyncio.TimeoutError as err:
                    raise AcsConnectionError(
                        f"Started {cmd}, got prompt {last.strip()!r} (not the ACS "
                        "configuration CLI) and could not leave it"
                    ) from err
                continue
            tried.append(f"{cmd} -> {last.strip()[-60:]!r}")
        raise AcsConnectionError(
            "Logged in to a shell but could not start the ACS CLI ("
            + "; ".join(tried)
            + "). Try logging in as admin instead of root."
        )

    async def close(self) -> None:
        """Close the session."""
        if self._proc is not None:
            try:
                self._proc.stdin.write("exit\n")
            except Exception:  # noqa: BLE001
                pass
            self._proc.close()
            self._proc = None
        if self._conn is not None:
            self._conn.close()
            try:
                await asyncio.wait_for(self._conn.wait_closed(), 5)
            except Exception:  # noqa: BLE001
                pass
            self._conn = None
        self._cwd = None

    @property
    def connected(self) -> bool:
        return self._conn is not None and self._proc is not None

    async def _read_until_prompt(
        self,
        allow_shell: bool = False,
        allow_other_cli: bool = False,
        echo: str | None = None,
        confirm: bool = False,
    ) -> str:
        """Read until a CLI prompt.

        With ``echo``, only a prompt that comes after the echoed command counts,
        so a stray earlier prompt can't be mistaken for this command's end.

        A "(yes, no)" confirmation is answered "yes" when ``confirm`` is set
        (outlet commands the user asked for) and "no" otherwise.
        """
        answered = 0
        assert self._proc is not None
        buf = ""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.command_timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError(
                    f"no CLI prompt within {self.command_timeout:.0f}s; last output: "
                    f"{parsers.strip_ansi(buf)[-200:]!r}"
                )
            try:
                chunk = await asyncio.wait_for(self._proc.stdout.read(65536), remaining)
            except asyncio.TimeoutError:
                if allow_shell and SHELL_PROMPT_RE.search(parsers.strip_ansi(buf)):
                    return parsers.strip_ansi(buf)
                raise asyncio.TimeoutError(
                    f"no CLI prompt within {self.command_timeout:.0f}s; last output: "
                    f"{parsers.strip_ansi(buf)[-200:]!r}"
                ) from None
            if not chunk:
                raise AcsConnectionError("Session closed by ACS")
            buf += chunk
            clean = parsers.strip_ansi(buf)
            last = clean.rstrip(" ").split("\n")[-1]
            if CLI_PROMPT_RE.search(last):
                if echo and echo not in clean:
                    # Prompt without our echo yet: a stale prompt. Allow a short
                    # grace period for the echo before accepting it anyway.
                    try:
                        more = await asyncio.wait_for(self._proc.stdout.read(65536), 1.0)
                    except asyncio.TimeoutError:
                        return clean
                    if not more:
                        raise AcsConnectionError("Session closed by ACS")
                    buf += more
                    continue
                if echo:
                    idx = clean.find(echo)
                    tail = clean[idx + len(echo):]
                    if not CLI_PROMPT_RE.search(tail.rstrip(" ").split("\n")[-1]) or "cli->" not in tail:
                        continue
                    return clean[idx:]
                return clean
            if allow_other_cli and OTHER_CLI_PROMPT_RE.search(last):
                return clean
            if CONFIRM_RE.search(last):
                # Count confirmation lines so each one is answered exactly once.
                confirms = sum(
                    1 for ln in clean.split("\n") if CONFIRM_RE.search(ln.rstrip(" "))
                )
                if confirms > answered:
                    answered = confirms
                    if answered > 3:
                        raise AcsCommandError(f"Unexpected repeated confirmation: {last.strip()}")
                    _LOGGER.debug("Answering %s to %r", "yes" if confirm else "no", last.strip())
                    self._proc.stdin.write("yes\n" if confirm else "no\n")
                continue
            if PAGER_RE.search(last):
                # Drop the pager prompt so it doesn't glue onto the next row.
                cut = buf.rfind("\n")
                buf = buf[: cut + 1] if cut >= 0 else ""
                self._proc.stdin.write(" ")
                continue
            if allow_shell and SHELL_PROMPT_RE.search(last) and "cli->" not in last:
                # Give the CLI a moment in case this is just part of a banner.
                try:
                    more = await asyncio.wait_for(self._proc.stdout.read(65536), 1.5)
                    if more:
                        buf += more
                        continue
                except asyncio.TimeoutError:
                    return clean

    # ------------------------------------------------------------------ commands

    async def run(self, command: str) -> str:
        """Run one CLI command and return its output (echo and prompt removed)."""
        async with self._lock:
            return await self._with_retry(lambda: self._run_locked(command))

    async def _with_retry(self, op):
        """Run ``op``; if the session broke, reconnect once and run it again.

        ``op`` must redo any ``cd`` it relies on, since a reconnect lands at /.
        """
        try:
            if not self.connected:
                await self.connect()
            return await op()
        except (AcsConnectionError, asyncssh.Error, OSError, asyncio.TimeoutError) as err:
            _LOGGER.debug("CLI operation failed (%s); reconnecting", err)
            await self.close()
            try:
                await self.connect()
                return await op()
            except (AcsConnectionError, asyncssh.Error, OSError, asyncio.TimeoutError) as err2:
                await self.close()
                raise AcsConnectionError(str(err2) or type(err2).__name__) from err2

    async def _run_locked(self, command: str, *, confirm: bool = False) -> str:
        if not self.connected:
            await self.connect()
        assert self._proc is not None
        self._proc.stdin.write(command + "\n")
        try:
            out = await self._read_until_prompt(echo=command.strip() or None, confirm=confirm)
        except asyncio.TimeoutError as err:
            raise AcsConnectionError(f"Command {command!r} failed: {err}") from err
        lines = out.split("\n")
        self._last_prompt = lines[-1] if lines else ""
        # Drop echoed command (first line containing it) and trailing prompt.
        if lines and command.strip() and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and CLI_PROMPT_RE.search(lines[-1]):
            lines = lines[:-1]
        return "\n".join(lines).strip("\n")

    async def _cd(self, path: str) -> None:
        if self._cwd == path:
            return
        self._cwd = None
        out = await self._run_locked(f"cd {path}")
        if parsers.is_error(out):
            raise AcsCommandError(f"cd {path}: {out.strip()}")
        # The prompt shows the leaf of the current path; make sure we're there.
        expected = path.rstrip("/").rsplit("/", 1)[-1] or "/"
        match = PROMPT_LEAF_RE.search(self._last_prompt or "")
        if match and match.group(1) != expected:
            raise AcsConnectionError(
                f"cd {path} left the CLI at {match.group(1)!r}; session out of sync"
            )
        self._cwd = path

    async def show(self, path: str) -> str:
        """``cd`` to an absolute path and ``show`` it."""

        async def op() -> str:
            await self._cd(path)
            return await self._run_locked("show")

        async with self._lock:
            return await self._with_retry(op)

    async def ls(self, path: str) -> list[str]:
        async def op() -> list[str]:
            await self._cd(path)
            return parsers.parse_ls(await self._run_locked("ls"))

        async with self._lock:
            return await self._with_retry(op)

    # ------------------------------------------------------------------ polling

    async def fetch_all(self) -> AcsData:
        """Poll everything the integration exposes."""
        data = AcsData()

        data.system = parsers.parse_kv(await self.show("/system/information"))

        try:
            data.usage = await self._fetch_usage()
        except AcsCommandError as err:
            _LOGGER.debug("Usage not available: %s", err)

        try:
            data.sessions = [
                sess
                for sess in parsers.parse_table(await self.show("/active_sessions"))
                if not self._is_own_session(sess)
            ]
        except AcsCommandError as err:
            _LOGGER.debug("Active sessions not available: %s", err)

        data.ports = await self._fetch_ports(data.sessions)

        try:
            data.pdus = await self._fetch_pdus()
        except AcsCommandError as err:
            _LOGGER.debug("Power management not available: %s", err)

        return data

    def _is_own_session(self, sess: dict[str, str]) -> bool:
        ip = parsers.find_col(sess, "client_ip")
        user = parsers.find_col(sess, "user")
        return bool(self._local_ip) and ip == self._local_ip and user == self.username

    async def _fetch_usage(self) -> dict[str, Any]:
        usage: dict[str, Any] = {}
        children = await self.ls("/system/usage")
        for child in children or [""]:
            path = f"/system/usage/{child}" if child else "/system/usage"
            text = await self.show(path)
            rows = parsers.parse_table(text)
            usage[child or "usage"] = rows or parsers.parse_kv(text)
        memory = _memory_percent(usage)
        if memory is not None:
            usage["memory_used_pct"] = memory
        return usage

    async def _fetch_ports(self, sessions: list[dict[str, str]]) -> dict[int, dict[str, Any]]:
        ports: dict[int, dict[str, Any]] = {}
        try:
            for row in parsers.parse_table(await self.show("/ports/serial_ports")):
                num = parsers.parse_number(parsers.find_col(row, "port", "col0"))
                if num is None:
                    continue
                ports[int(num)] = {
                    "number": int(num),
                    "device": parsers.find_col(row, "device"),
                    "name": parsers.find_col(row, "name"),
                    "profile": (parsers.find_col(row, "profile") or "").lower(),
                    "settings": parsers.find_col(row, "settings"),
                    "status": None,
                    "users": [],
                }
        except AcsCommandError as err:
            _LOGGER.debug("Serial port config not available: %s", err)

        # Access-level view gives Idle / In-Use per target.
        try:
            for row in parsers.parse_table(await self.show("/access")):
                name = parsers.find_col(row, "name")
                port_raw = (parsers.find_col(row, "port") or "").strip()
                status = parsers.find_col(row, "status")
                kind = (row.get("type") or "").lower()
                # PDUs appear here too (port "1/1", status "10/10"); skip them.
                if not re.fullmatch(r"\d+", port_raw) or (kind and kind != "serial"):
                    continue
                target = ports.get(int(port_raw)) or next(
                    (p for p in ports.values() if p["name"] == name), None
                )
                if target is not None and target.get("profile") == "power":
                    continue
                if target is not None:
                    target["status"] = status
                    target["access_name"] = name
        except AcsCommandError as err:
            _LOGGER.debug("Access view not available: %s", err)

        for sess in sessions:
            tgt = parsers.find_col(sess, "target_name", "target")
            user = parsers.find_col(sess, "user")
            if not tgt:
                continue
            for port in ports.values():
                if tgt in (port.get("name"), port.get("access_name")):
                    port["users"].append(user)
        return ports

    async def _fetch_pdus(self) -> dict[str, dict[str, Any]]:
        pdus: dict[str, dict[str, Any]] = {}
        rows = parsers.parse_table(await self.show("/power_management/pdus"))
        for row in rows:
            pdu = parsers.interpret_pdu_row(row)
            if not pdu["id"] or not SAFE_ID_RE.match(pdu["id"]):
                continue
            base = f"/power_management/pdus/{pdu['id']}"
            # Firmware 3.x: overview has current/voltage/power/pf/energy for the PDU.
            try:
                overview = parsers.parse_table(await self.show(f"{base}/overview"))
                pdu_row = next(
                    (r for r in overview if (r.get("scope") or "").lower() == "pdu"),
                    overview[0] if overview else None,
                )
                if pdu_row:
                    pdu["readings"].update(parsers.readings_from_row(pdu_row))
                    pdu["alarm"] = pdu_row.get("alarm") or pdu["alarm"]
                pdu["overview"] = overview
            except AcsCommandError:
                # Older layout: key/value details on the PDU node itself.
                try:
                    details = parsers.parse_kv(await self.show(base))
                    for key, val in details.items():
                        reading = parsers.READING_KEYS.get(key)
                        num = parsers.parse_number(val)
                        if reading and num is not None:
                            pdu["readings"].setdefault(reading, num)
                except AcsCommandError:
                    pass
            try:
                env = parsers.parse_table(await self.show(f"{base}/environment"))
                pdu["environment"] = env
                for env_row in env:
                    label = f"{env_row.get('name', '')} {env_row.get('type', '')}".lower()
                    if "temp" in label and "temperature" not in pdu["readings"]:
                        temp = parsers.parse_temperature(env_row.get("value"))
                        if temp is not None:
                            pdu["readings"]["temperature"] = temp
            except AcsCommandError:
                pdu["environment"] = []
            pdu["outlets"] = await self._fetch_outlets(pdu["id"])
            pdus[pdu["id"]] = pdu
        return pdus

    async def _fetch_outlets(self, pdu_id: str) -> dict[int, dict[str, Any]]:
        for path in (
            f"/power_management/pdus/{pdu_id}/outlets",
            f"/access/{pdu_id}/outlets",
        ):
            try:
                rows = parsers.parse_table(await self.show(path))
            except AcsCommandError:
                continue
            if rows:
                return {o["number"]: o for o in parsers.interpret_outlets(rows)}
        return {}

    # ------------------------------------------------------------------ control

    async def outlet_action(self, pdu_id: str, outlet: int, action: str) -> None:
        """Run ``on``/``off``/``cycle``/``lock``/``unlock`` on one outlet."""
        if action not in {"on", "off", "cycle", "lock", "unlock"}:
            raise ValueError(f"Unsupported action {action}")
        if not SAFE_ID_RE.match(pdu_id):
            raise ValueError(f"Unsafe PDU id {pdu_id!r}")
        outlet = int(outlet)
        paths = [f"/power_management/pdus/{pdu_id}/outlets"]
        if action in {"on", "off", "cycle"}:
            paths = [f"/access/{pdu_id}", f"/access/{pdu_id}/outlets", *paths]
        last_err = ""
        async with self._lock:
            for path in paths:
                try:
                    await self._cd(path)
                except AcsCommandError as err:
                    last_err = str(err)
                    continue
                try:
                    out = await self._run_locked(f"{action} {outlet}", confirm=True)
                except AcsConnectionError:
                    # Don't leave the CLI mid-command (e.g. at a prompt) for the next poll.
                    await self.close()
                    raise
                if not parsers.is_error(out):
                    return
                last_err = out.strip()
        raise AcsCommandError(f"{action} outlet {outlet} on {pdu_id} failed: {last_err}")

    async def raw_dump(self) -> dict[str, str]:
        """Raw output of the views we parse, for diagnostics."""
        dump: dict[str, str] = {}
        paths = [
            "/system/information",
            "/system/usage",
            "/active_sessions",
            "/ports/serial_ports",
            "/access",
            "/power_management/pdus",
        ]
        try:
            for child in await self.ls("/system/usage"):
                paths.append(f"/system/usage/{child}")
        except AcsCommandError:
            pass
        try:
            rows = parsers.parse_table(await self.show("/power_management/pdus"))
            for row in rows:
                pid = parsers.interpret_pdu_row(row)["id"]
                if pid and SAFE_ID_RE.match(pid):
                    paths += [
                        f"/power_management/pdus/{pid}/{leaf}"
                        for leaf in (
                            "overview", "outlets", "current", "voltage",
                            "power_consumption", "energy_consumption", "environment",
                        )
                    ] + [f"/access/{pid}"]
        except AcsCommandError:
            pass
        for path in paths:
            try:
                dump[path] = await self.show(path)
            except AcsError as err:
                dump[path] = f"<error: {err}>"
            try:
                dump[f"{path} [ls]"] = " ".join(await self.ls(path))
            except AcsError:
                pass
        return dump


def _memory_percent(usage: dict[str, Any]) -> float | None:
    """Best-effort memory used % from whatever /system/usage returned."""
    for key, value in usage.items():
        if "mem" not in key:
            continue
        rows = value if isinstance(value, list) else [value]
        for row in rows:
            if not isinstance(row, dict):
                continue
            total = parsers.parse_number(parsers.find_col(row, "total"))
            used = parsers.parse_number(parsers.find_col(row, "used"))
            free = parsers.parse_number(parsers.find_col(row, "free"))
            pct = parsers.find_col(row, "use_pct", "used_pct", "pct")
            if pct is not None and parsers.parse_number(pct) is not None:
                return parsers.parse_number(pct)
            if total and used is not None:
                return round(used / total * 100, 1)
            if total and free is not None:
                return round((total - free) / total * 100, 1)
    return None


def _last_line(text: str) -> str:
    return text.rstrip("\n").split("\n")[-1]
