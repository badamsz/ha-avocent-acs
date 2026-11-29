"""A tiny fake ACS 6000 CLI served over SSH, for testing the client.

Output text is modelled on the ACS 6000 Command Reference Guide. Run directly
to poke at it by hand:  python tests/mock_acs.py  (then ssh -p 8022 admin@localhost,
password "avocent").
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import asyncssh

SYSTEM_INFO = """\
type: ACS6048
name: acs6048-lab
ip address: 192.168.10.20
model: ACS6048DAC
part number: ACS6048DAC-404
serial number: 0520123456
firmware: 3.6.0.11
bootcode: 1.0.12
date: Sat Nov 28 23:20:01 EST 2026
uptime: 12 days, 3 hours, 4 minutes, 5 seconds
power supply #1: on
power supply #2: off
"""

# Verbatim from a real ACS6048 on firmware 3.9.0.4 (serial changed).
SYSTEM_INFO_39 = """\
serial number: 0520999999
type: ACS6048 with auxiliary port and dual power supply
bootcode: 2.0.2.4 (Jan 30 2013 - 05:28:03)
firmware: 3.9.0.4 (Aug 5 2021 - 13:32:26)
booted from: hardware
power supply 1: on
power supply 2: on
cpu: 440EPX
revision: 24.208 (pvr 2162 18d0)
bogomips: 1066.66
"""

USAGE_MEMORY = """\
Memory Type     Total (kB)   Used (kB)  Free (kB)
=============== ============ ========== ==========
Memory          1034508      412300     622208
"""

SESSIONS = """\
ID   User       Client IP       Session Type  Target Name
==== ========== =============== ============= ===============
1    admin      192.168.10.5    SSH           CLI
2    brian      192.168.10.6    SSH           core-switch-01
"""

SERIAL_PORTS_HEADER = """\
Port Device Name               Profile Settings
==== ====== ================== ======= =========================
"""

ACCESS_HEADER = """\
Name                Port Type    Status
=================== ==== ======= =======
"""

PDUS = """\
PDU ID       Serial Port  Model          Vendor   Outlets  Current (A)  Power (W)
============ ============ ============== ======== ======== ============ =========
PM8_1        47           PM8i-20        Avocent  8        3.2          690
"""


FIXTURES = Path(__file__).parent / "fixtures"


class FakeAcs:
    """State shared by all sessions."""

    def __init__(self) -> None:
        self.profile = "guide"
        self.outlets = {i: (f"outlet{i}" if i != 1 else "nas", i % 2 == 1) for i in range(1, 9)}
        self.locked: set[int] = set()
        self.commands: list[tuple[str, str]] = []
        self.paginate = True
        self.cli_command = "CLI"
        self.other_cli_command: str | None = None
        self.system_info = SYSTEM_INFO
        # Boot-time quirks seen on a real ACS6048: bell after the prompt, a
        # stray second prompt shortly after startup, early keystrokes dropped.
        self.bell = False
        self.confirmations: list[str] = []
        self.startup_glitch = False

    def serial_ports(self) -> str:
        rows = []
        for n in range(1, 49):
            name = "core-switch-01" if n == 2 else ("PM8_1" if n == 47 else f"ttyS{n}")
            profile = "power" if n == 47 else ("cas" if n <= 4 else "disabled")
            rows.append(f"{n:<4} ttyS{n:<2} {name:<18} {profile:<7} 9600_8N1_telnet-ssh_local")
        return SERIAL_PORTS_HEADER + "\n".join(rows) + "\n"

    def access(self) -> str:
        rows = []
        for n in range(1, 5):
            name = "core-switch-01" if n == 2 else f"ttyS{n}"
            status = "In-Use" if n == 2 else "Idle"
            rows.append(f"{name:<19} {n:<4} serial  {status}")
        rows.append(f"{'PM8_1':<19} {47:<4} power   Idle")
        return ACCESS_HEADER + "\n".join(rows) + "\n"

    def outlet_table(self) -> str:
        head = (
            "Outlet Name                 Status  Lock\n"
            "====== ==================== ======= ========\n"
        )
        rows = [
            f"{n:<6} {name:<20} {'ON' if on else 'OFF':<7} {'locked' if n in self.locked else 'unlocked'}"
            for n, (name, on) in self.outlets.items()
        ]
        return head + "\n".join(rows) + "\n"

    def handle(self, cwd: str, cmd: str) -> tuple[str, str]:
        """Return (new_cwd, output)."""
        self.commands.append((cwd, cmd))
        parts = cmd.split()
        if not parts:
            return cwd, ""
        verb, args = parts[0], parts[1:]
        if verb == "cd":
            target = args[0] if args else "/"
            new = target if target.startswith("/") else cwd.rstrip("/") + "/" + target
            if new.rstrip("/") not in self.paths():
                return cwd, f"Error: Invalid path: {target}"
            return new.rstrip("/") or "/", ""
        if verb == "show":
            return cwd, self.views().get(cwd, "")
        if verb == "ls":
            kids = sorted(
                p[len(cwd.rstrip("/")) + 1 :].split("/")[0]
                for p in self.paths()
                if p.startswith(cwd.rstrip("/") + "/") and p != cwd
            )
            return cwd, "  ".join(f"{k}/" for k in dict.fromkeys(kids))
        if self.profile == "fw39" and verb in {"on", "off", "cycle"} and cwd.startswith("/access/PDU_"):
            pdu = cwd.split("/")[2]
            if not args or not args[0].isdigit() or int(args[0]) not in self.pdu_outlets[pdu]:
                return cwd, f" Error: invalid outlet {args[0] if args else ''}"
            n = int(args[0])
            name, _ = self.pdu_outlets[pdu][n]
            self.pdu_outlets[pdu][n] = (name, verb != "off")
            return cwd, ""
        if verb in {"on", "off", "cycle"} and cwd == "/access/PM8_1":
            n = int(args[0])
            name, _ = self.outlets[n]
            if n in self.locked:
                return cwd, f"Error: outlet {n} is locked"
            self.outlets[n] = (name, verb != "off")
            return cwd, f"Outlet {n} turned {verb}."
        if verb in {"lock", "unlock"} and cwd == "/power_management/pdus/PM8_1/outlets":
            n = int(args[0])
            (self.locked.add if verb == "lock" else self.locked.discard)(n)
            return cwd, ""
        return cwd, f"Error: Invalid command: {verb}"

    def views(self) -> dict[str, str]:
        if self.profile == "fw39":
            return self.views_fw39()
        return {
            "/system/information": self.system_info,
            "/system/usage/memory": USAGE_MEMORY,
            "/active_sessions": SESSIONS,
            "/ports/serial_ports": self.serial_ports(),
            "/access": self.access(),
            "/power_management/pdus": PDUS,
            "/power_management/pdus/PM8_1": "pdu id: PM8_1\nmodel: PM8i-20\ntemperature: 31.5 C\n",
            "/power_management/pdus/PM8_1/outlets": self.outlet_table(),
            "/access/PM8_1/outlets": self.outlet_table(),
        }

    def paths(self) -> set[str]:
        views = set(self.views())
        if self.profile == "fw39":
            dirs = {"/"}
            for v in views:
                parts = v.split("/")[1:]
                for n in range(1, len(parts) + 1):
                    dirs.add("/" + "/".join(parts[:n]))
            dirs |= {"/access/PDU_A", "/access/PDU_B", "/system/usage"}
            return dirs
        base = {"/", "/system", "/system/usage", "/power_management", "/access/PM8_1", "/ports"}
        return base | views

    # --- firmware 3.9 profile: verbatim output captured from a real ACS6048 ---

    def use_fw39(self) -> None:
        self.profile = "fw39"
        raw = json.loads((FIXTURES / "acs6048_fw39" / "views.json").read_text())
        self.fw39 = {k: v for k, v in raw.items() if not k.endswith("[ls]")}
        self.system_info = self.fw39["/system/information"]
        names = re.findall(r"^\s+(\d+)\s+(\S+)\s+(on|off)\s*$",
                           self.fw39["/power_management/pdus/PDU_A/outlets"], re.M)
        self.pdu_outlets = {
            "PDU_A": {int(n): (name, st == "on") for n, name, st in names},
            "PDU_B": {n: (f"PDU_B_outlet_{n}", n <= 4) for n in range(1, 11)},
        }
        self.outlets = self.pdu_outlets["PDU_A"]
        self.pdu_cli_path = "/access/{pdu}"

    def _fw39_outlet_table(self, pdu: str) -> str:
        rows = [
            f"  {n:<6}  {name:<16}  {'on' if on else 'off':<6}"
            for n, (name, on) in self.pdu_outlets[pdu].items()
        ]
        return (
            "  outlet  name              status\n"
            "  ======  ================  ======\n"
            + "\n".join(rows)
            + "\n\nType ls to see available sub-nodes.\n"
        )

    def views_fw39(self) -> dict[str, str]:
        v = dict(self.fw39)
        v["/system/information"] = self.system_info
        v["/power_management/pdus/PDU_A/outlets"] = self._fw39_outlet_table("PDU_A")
        on_b = sum(1 for _, on in self.pdu_outlets["PDU_B"].values() if on)
        on_a = sum(1 for _, on in self.pdu_outlets["PDU_A"].values() if on)
        v["/power_management/pdus"] = re.sub(r"10/10 ", f"{on_a}/10".ljust(6), v["/power_management/pdus"], count=1)
        v["/power_management/pdus"] = re.sub(r"4/10  ", f"{on_b}/10".ljust(6), v["/power_management/pdus"], count=1)
        for leaf in ("overview", "current", "voltage", "environment", "power_consumption", "energy_consumption"):
            a = v[f"/power_management/pdus/PDU_A/{leaf}"]
            v[f"/power_management/pdus/PDU_B/{leaf}"] = a.replace("PDU_A", "PDU_B").replace("2.9 ", "0.4 ")
        v["/power_management/pdus/PDU_B/outlets"] = self._fw39_outlet_table("PDU_B")
        return v


def prompt(cwd: str, bell: bool = False) -> str:
    leaf = cwd.rstrip("/").split("/")[-1] or "/"
    return f"--:- {leaf} cli-> " + ("\x07" if bell else "")


ROOT_BANNER = (
    "WARNING: Improper use of shell commands could lead to data loss,\r\n"
    "the deletion of important system files or other unexpected result.\r\n"
    "Please double-check your syntax when typing shell commands.\r\n\r\n"
)


async def run_session(process: asyncssh.SSHServerProcess, acs: FakeAcs) -> None:
    if process.get_extra_info("username") == "root":
        # Root lands in bash; the ACS CLI has to be started by hand.
        process.stdout.write(ROOT_BANNER + "[root@ACS6048 ~]# ")
        async for line in process.stdin:
            cmd = line.strip()
            process.stdout.write(cmd + "\r\n")
            if cmd == acs.cli_command:
                break
            if cmd == acs.other_cli_command:
                # The other on-box CLI: "cli>" prompt, cd/exit invalid, Ctrl-D leaves.
                process.stdout.write("\r\n        - Thanks for using the CLI -\r\n\r\ncli>")
                buf = ""
                while True:
                    ch = await process.stdin.read(1)
                    if not ch:
                        break
                    if ch == "\n":
                        word = buf.strip().split(" ")[0]
                        if word == "quit":
                            break
                        process.stdout.write(f"\r\n Keyword [{word}] is invalid.\r\ncli>" if word else "\r\ncli>")
                        buf = ""
                    else:
                        buf += ch
                process.stdout.write("\r\n[root@ACS6048 ~]# ")
                continue
            if cmd == "exit":
                process.exit(0)
                return
            process.stdout.write(f"-bash: {cmd}: command not found\r\n" if cmd else "")
            process.stdout.write("[root@ACS6048 ~]# ")
    cwd = "/"
    loop = asyncio.get_running_loop()
    started = loop.time()
    process.stdout.write("Welcome to ACS6000 acs6048-lab.\r\nType help for more information\r\n")
    process.stdout.write(prompt(cwd, acs.bell))
    if acs.startup_glitch:
        async def stray() -> None:
            await asyncio.sleep(0.3)
            process.stdout.write("\r\n" + prompt(cwd, True))
        asyncio.ensure_future(stray())
    try:
        async for line in process.stdin:
            cmd = line.strip()
            if acs.startup_glitch and loop.time() - started < 0.6:
                process.stdout.write("\x07")  # not ready yet: input dropped
                continue
            process.stdout.write(cmd + "\r\n")  # echo
            if cmd == "exit":
                break
            verb = cmd.split(" ")[0] if cmd else ""
            if acs.profile == "fw39" and verb in {"on", "off", "cycle"} and cwd.startswith("/access/PDU_"):
                # Firmware 3.9 asks before switching outlets.
                word = {"on": "turn on", "off": "turn off", "cycle": "cycle"}[verb]
                process.stdout.write(f"Are you sure you want to {word} the outlet(s)? (yes, no) : ")
                answer = (await process.stdin.readline()).strip()
                process.stdout.write(answer + "\r\n")
                acs.confirmations.append(answer)
                if answer != "yes":
                    process.stdout.write(prompt(cwd, acs.bell))
                    continue
            cwd, out = acs.handle(cwd, cmd)
            lines = out.splitlines()
            if acs.paginate and len(lines) > 30:
                process.stdout.write("\r\n".join(lines[:30]) + "\r\n--More--")
                await process.stdin.read(1)
                process.stdout.write("\r        \r")
                lines = lines[30:]
            if lines:
                process.stdout.write("\x1b[0m" + "\r\n".join(lines) + "\r\n")
            process.stdout.write(prompt(cwd, acs.bell))
    except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, asyncssh.ConnectionLost):
        pass
    process.exit(0)


class _Server(asyncssh.SSHServer):
    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username in ("admin", "root") and password == "avocent"


async def start(port: int = 0, acs: FakeAcs | None = None) -> tuple[Any, FakeAcs, int]:
    acs = acs or FakeAcs()
    key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(
        _Server,
        "127.0.0.1",
        port,
        server_host_keys=[key],
        process_factory=lambda p: run_session(p, acs),
        line_editor=False,
    )
    bound = server.sockets[0].getsockname()[1]
    return server, acs, bound


if __name__ == "__main__":
    async def _main() -> None:
        _, _, p = await start(8022)
        print(f"Fake ACS listening on 127.0.0.1:{p} (admin / avocent)")
        await asyncio.Event().wait()

    asyncio.run(_main())
