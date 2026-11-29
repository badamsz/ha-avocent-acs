from acs_standalone import parsers


def test_table_from_guide():
    text = (
        "Port Device Name               Profile Settings\n"
        "==== ====== ================== ======= =========================\n"
        "1    ttys1  ACS6016-0088664422 cas     9600_8N1_telnet-ssh_local\n"
    )
    rows = parsers.parse_table(text)
    assert rows == [{
        "port": "1", "device": "ttys1", "name": "ACS6016-0088664422",
        "profile": "cas", "settings": "9600_8N1_telnet-ssh_local",
    }]


def test_table_value_with_spaces_and_overrun():
    text = (
        "Name     Port Status\n"
        "======== ==== =======\n"
        "core sw  2    In-Use\n"
        "verylongname 3 Idle\n"
    )
    rows = parsers.parse_table(text)
    assert rows[0]["name"] == "core sw"
    assert rows[1]["name"] == "verylongname"
    assert rows[1]["status"] == "Idle"


def test_kv_both_styles():
    kv = parsers.parse_kv("type: ACS6048\nstatus = enabled\nPower Supply #1: ON\n--:- / cli->")
    assert kv == {"type": "ACS6048", "status": "enabled", "power_supply_1": "ON"}


def test_uptime_formats():
    assert parsers.parse_uptime("1 day, 2 hours, 3 minutes") == 93780
    assert parsers.parse_uptime("3d 01:00:05") == 3 * 86400 + 3605
    assert parsers.parse_uptime("garbage") is None


def test_outlets_access_view_columns():
    rows = parsers.parse_table(
        "Name      Port Type   Status Action\n"
        "========= ==== ====== ====== ======\n"
        "nas       1    outlet ON     \n"
        "router    2    outlet OFF    \n"
    )
    outlets = parsers.interpret_outlets(rows)
    assert [(o["number"], o["name"], o["state"]) for o in outlets] == [(1, "nas", True), (2, "router", False)]


def test_ansi_and_errors():
    assert parsers.strip_ansi("\x1b[0mhi\r") == "hi"
    assert parsers.is_error("Error: Invalid path")
    assert not parsers.is_error("Outlet 2 turned on.")
