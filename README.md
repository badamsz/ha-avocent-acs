# Avocent ACS 6000 for Home Assistant

A Home Assistant custom integration for the Vertiv/Avocent **ACS 6000** console server
family (ACS 6004 → ACS 6048). It talks to the ACS over **SSH, driving its CLI** —
the same interface you use by hand — instead of SNMP.

Why the CLI? The ACS 6000 has no REST API (Vertiv only added one on the newer
ACS 800/8000). SNMP is effectively read-only for this use and its PDU coverage is limited. The CLI is the
one interface that can read everything *and* switch PDU outlets.

## What you get

| Entity | Notes |
|---|---|
| **Switch** per PDU outlet | On/off through the ACS's power management, using the outlet name from the PDU |
| **Button** per outlet | Power cycle (uses the PDU's own cycle delay) |
| **Switch** per outlet lock | Avocent/Cyclades PDUs only; disabled by default |
| **Sensor** per PDU | Current, power, voltage, temperature, energy — whichever the PDU reports |
| **Sensor** per serial port | `idle` / `in_use` / `disabled`, with target name, profile, settings and connected users as attributes. CAS ports are enabled by default; the rest are created but disabled |
| **Sensor** ports in use / active sessions | Session list (user, client IP, target) as attributes |
| **Binary sensor** per power supply | For dual-PSU (DAC) models |
| **Sensor** last boot, firmware, memory used | Diagnostics; firmware sensor carries all of `/system/information` as attributes |

## Install

**HACS:** add this repo as a custom repository (category *Integration*), install,
and restart Home Assistant.

**Manual:** copy `custom_components/avocent_acs` into your HA `config/custom_components/`
and restart.

Then go to **Settings → Devices & services → Add integration → Avocent ACS 6000**.

## Setup notes

* **Account:** use an account that lands in the CLI (`admin` does by default). If you
  use `root`, the integration starts `CLI` for you. A dedicated account is better:
  it needs read access to the system and ports, plus power management rights for
  the PDUs you want to control.
* **Host key pinning:** the SSH host key fingerprint is recorded the first time you
  connect (trust on first use). If it ever changes — for example after a reflash —
  HA raises a re-authentication prompt that shows the old fingerprint. It doesn't
  silently accept the new key.
* **Old firmware:** if setup says it can't connect, enable *Allow legacy SSH
  algorithms* (adds `diffie-hellman-group14-sha1`, `ssh-rsa`, CBC ciphers, and so on).
* **Polling:** every 30 s by default (configurable down to 10 s). The integration
  keeps one SSH session open between polls and reconnects if the ACS drops it on
  idle. Outlet commands go out right away and trigger a refresh.
* **Load on the box:** one poll is roughly 6 + 2×(number of PDUs) `show` commands
  in a single session.

## If something parses wrong

The CLI output format differs a little between firmware builds. Download
**diagnostics** from the integration page: it includes the parsed data and the
raw CLI output of every view the integration reads, with passwords, serials and
IPs redacted. That raw output is enough to fix a parser.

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

CLI views used: `/system/information`, `/system/usage/*`, `/active_sessions`,
`/ports/serial_ports`, `/access`, `/power_management/pdus[/<id>[/outlets]]`.
Outlet control runs `on|off|cycle <n>` from `/access/<pdu>` (falling back to the
`power_management` path), and `lock|unlock <n>` from
`/power_management/pdus/<pdu>/outlets`. PDU IDs are checked against
`[A-Za-z0-9_.-]` before they're ever put into a command.

## Development

```bash
pip install -r requirements_test.txt
pytest                                                          # parsers + client against a fake ACS over real SSH
pytest tests_ha -c /dev/null --rootdir=. -o asyncio_mode=auto   # full HA setup, entities, outlet control, reauth
python tests/mock_acs.py                                        # fake ACS on :8022 (admin / avocent) to poke at by hand
```

The fake ACS (`tests/mock_acs.py`) emulates the CLI prompt, `--More--` paging,
ANSI noise, a 48-port ACS 6048 and an 8-outlet Avocent PM PDU.
