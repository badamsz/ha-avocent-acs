# Avocent ACS 6000 for Home Assistant

A Home Assistant custom integration for the Vertiv/Avocent **ACS 6000** console server
family (ACS 6004 → ACS 6048) and the PDUs chained off its serial ports. It talks to
the ACS over **SSH and drives its CLI**, the same interface you use by hand, instead
of SNMP.

**Tested on:** ACS 6048 (dual power supply) running firmware 3.9.0.4, with two
Cyclades PM10i/20A PDUs. Other ACS 6000 models and firmware should work; if something
parses wrong, see [Reporting problems](#reporting-problems).

## Why not SNMP?

The ACS 6000 has no REST API (Vertiv only added one on the newer ACS 800/8000).
SNMP control of chained PDUs works, but it's painful:

* Every outlet needs hand-mapped status and command OIDs and payloads.
* Switching outlets needs a read/write SNMP community on your out-of-band
  management box.
* On some firmware the SNMP agent returns the first value in a table for a GET, no
  matter which OID you ask for (only GETNEXT walks work), so per-PDU readings past
  the first are unreliable.
* No names, serial port status, PSU state, PDU temperature or alarms.

The CLI can read all of it and switch outlets, over one SSH session.

## What you get

**Console server device**

| Entity | Notes |
|---|---|
| **Binary sensor** per power supply | Dual-PSU models |
| **Sensor** per serial port | `idle` / `in_use` / `disabled`, with target name, profile, settings and connected users as attributes. Enabled by default for console (CAS) ports you've given a name; default-named and non-console ports are created disabled. |
| **Sensor** ports in use | Count, plus the list of ports in use |
| **Sensor** active sessions | Count, with user / client IP / target as attributes. The integration's own session is excluded. |
| **Sensor** firmware | Diagnostic; carries all of `/system/information` as attributes |
| **Sensor** last boot, memory used | Only when the firmware reports uptime / memory usage |

**One device per PDU** (linked under the console server)

| Entity | Notes |
|---|---|
| **Switch** per outlet | On / off, named from the PDU's outlet names |
| **Button** per outlet | Power cycle, using the PDU's own cycle delay |
| **Sensor** current, voltage, power, power factor, energy, temperature | Whichever the PDU reports. `n/a` values aren't created. |
| **Binary sensor** alarm | On when the PDU's alarm state isn't `normal` |
| **Switch** per outlet lock | Only for PDUs that report a lock column; disabled by default |

> [!WARNING]
> HA's switches and buttons have no confirmation step. If an outlet powers the ACS
> itself, or the router/switch between Home Assistant and the ACS, turning it off
> from HA cuts HA off from the box that would turn it back on. Prefer the
> **power cycle** button for those outlets (the PDU turns the outlet back on by itself),
> keep them out of voice assistants, or disable their switches.

## Install

**HACS:** add this repo as a custom repository (category *Integration*), install
**Avocent ACS 6000**, and restart Home Assistant.

**Manual:** copy `custom_components/avocent_acs` into your HA `config/custom_components/`
and restart.

Then go to **Settings → Devices & services → Add integration → Avocent ACS 6000**
and enter the ACS's address, SSH port and login.

## Setup notes

* **Account:** `admin` lands straight in the ACS CLI. `root` lands in a Linux shell;
  the integration starts the ACS CLI (`cli`) for you. A dedicated account is
  best: it needs read access to system and port info, plus power management rights
  for the PDUs you want to control.
* **Host key pinning:** the SSH host key fingerprint is recorded the first time you
  connect (trust on first use). If it ever changes, for example after a reflash,
  HA raises a re-authentication prompt that shows the old fingerprint instead of
  silently accepting the new key.
* **Old firmware:** if setup says it can't connect, enable *Allow legacy SSH
  algorithms* (adds `diffie-hellman-group14-sha1`, `ssh-rsa`, CBC ciphers, and so on).
  Firmware 3.9 negotiates modern algorithms and doesn't need it.
* **Polling:** every 30 s by default (configurable down to 10 s). One SSH session
  stays open between polls and is re-opened if the ACS drops it. Outlet commands go
  out immediately and trigger a refresh.
* **Load on the box:** one poll is about 6 + 3×(number of PDUs) `show` commands in
  a single session.
* **Moving off SNMP:** once your outlets are here, remove any SNMP switch/sensor
  config for the ACS, and consider removing or restricting its read/write SNMP
  community.

## Reporting problems

The CLI output differs between firmware builds. On the integration page, open ⋮ →
**Download diagnostics** and attach the file to an issue. It contains the parsed data
plus the raw CLI output of every view the integration reads, with the password,
serial number and IP addresses redacted. That's usually enough to fix a parser.

For a live trace:

```yaml
logger:
  logs:
    custom_components.avocent_acs: debug
```

## How it works

```
custom_components/avocent_acs/
  client.py       asyncssh session, prompt/pager handling, polling, outlet commands (no HA imports)
  parsers.py      table / key-value parsers for ACS CLI output (pure Python)
  coordinator.py  DataUpdateCoordinator wrapper
  config_flow.py  setup, reauth (host key re-pin), options
  sensor.py / binary_sensor.py / switch.py / button.py
  diagnostics.py  parsed + raw CLI dump
```

**CLI views read**

| View | Used for |
|---|---|
| `/system/information` | Model, serial, firmware, power supplies |
| `/system/usage/*` | Memory used (when present) |
| `/active_sessions` | Sessions |
| `/ports/serial_ports`, `/access` | Port names, profiles, settings, idle/in-use state |
| `/power_management/pdus` | PDU list: model, vendor, position, status, outlets on/total, alarm |
| `/power_management/pdus/<pdu>/overview` | Current, voltage, power, power factor, energy |
| `/power_management/pdus/<pdu>/environment` | Temperature |
| `/power_management/pdus/<pdu>/outlets` | Outlet names and states |

**Outlet control** runs `on|off|cycle <n>` from `/access/<pdu>` (falling back to the
`power_management` path) and `lock|unlock <n>` from
`/power_management/pdus/<pdu>/outlets`. PDU IDs are checked against `[A-Za-z0-9_.-]`
before they're ever put into a command.

**CLI quirks handled**

* **Two CLIs:** some firmware ships both `cli` (the ACS configuration CLI,
  prompt `--:- / cli->`) and `CLI` (a different CLI, prompt `cli>`, which rejects
  `cd`/`exit`). From a shell, the integration starts `cli`, and if it ever lands in
  `cli>` it leaves with `quit`.
* **Outlet confirmation:** outlet commands ask `Are you sure …? (yes, no)`. The
  integration answers `yes` only for outlet commands you trigger, and `no` to any
  other confirmation.
* **Terminal noise:** a bell (`\x07`) can follow the prompt, a stray second prompt
  can arrive just after login, and early keystrokes can be dropped. The client waits
  for the CLI to settle, only accepts a prompt that follows its own command echo,
  checks every `cd` against the prompt, and retries a whole operation after a
  reconnect.
* **Fixed-width tables** are parsed from the `====` underline, so values with
  spaces (dates, port settings) stay in their column. Rows that `/access` lists for
  PDUs (port `1/1`, status `10/10`) don't leak into serial port state.

## Compatibility

* Home Assistant 2025.4 or newer. On newer releases, PDU devices are linked with
  `via_device_id`; older ones use `via_device`.
* Requires `asyncssh>=2.17`. Home Assistant installs the newest version that fits
  its own `cryptography` pin: 2.24.x on HA 2026.7 and newer (asyncssh 2.24 needs
  `cryptography>=48.0.1`), 2.23.x on older releases.

## Development

```bash
pip install -r requirements_test.txt
pytest                                                          # parsers + client against a fake ACS over real SSH
pytest tests_ha -c /dev/null --rootdir=. -o asyncio_mode=auto   # full HA setup, entities, outlet control, reauth
python tests/mock_acs.py                                        # fake ACS on :8022 (admin / avocent) to poke at by hand
```

The fake ACS (`tests/mock_acs.py`) serves the CLI over real SSH. It has two
profiles:

* **guide:** output as described in Vertiv's CLI reference: a 48-port ACS 6048 and an
  8-outlet Avocent PM PDU.
* **fw39:** verbatim output captured from an ACS 6048 on firmware 3.9
  (`tests/fixtures/acs6048_fw39`), with root login into a shell, both CLIs,
  outlet confirmations, and the terminal quirks above.
