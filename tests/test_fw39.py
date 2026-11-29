"""Against verbatim output from a real ACS6048 on firmware 3.9.0.4."""

import pytest

import mock_acs
from acs_standalone import client as acs_client


@pytest.fixture
async def fw39():
    server, state, port = await mock_acs.start()
    state.use_fw39()
    state.cli_command, state.other_cli_command = "cli", "CLI"
    c = acs_client.AcsClient("127.0.0.1", "root", "avocent", port, command_timeout=5)
    yield c, state
    await c.close()
    server.close()


async def test_pdus(fw39):
    c, _ = fw39
    data = await c.fetch_all()
    assert set(data.pdus) == {"PDU_A", "PDU_B"}
    a = data.pdus["PDU_A"]
    assert a["model"] == "PM10i/20A"
    assert a["vendor"] == "Cyclades"
    assert a["port"] == "ttyS1/1"
    assert a["outlet_count"] == 10
    assert a["status"] == "on line"
    assert a["alarm"] == "normal"
    assert a["readings"] == {"current": 2.9, "voltage": 120.0, "temperature": 35.0}
    assert data.pdus["PDU_B"]["readings"]["current"] == 0.4


async def test_outlets(fw39):
    c, _ = fw39
    outlets = (await c.fetch_all()).pdus["PDU_A"]["outlets"]
    assert len(outlets) == 10
    assert outlets[2]["name"] == "USW-AGG_2"
    assert outlets[6]["name"] == "UDM_Pro_6"
    assert all(o["state"] is True for o in outlets.values())
    assert all(o["locked"] is None for o in outlets.values())
    b = (await c.fetch_all()).pdus["PDU_B"]["outlets"]
    assert [n for n, o in b.items() if o["state"]] == [1, 2, 3, 4]


async def test_ports(fw39):
    c, _ = fw39
    ports = (await c.fetch_all()).ports
    assert len(ports) == 48
    assert ports[1]["profile"] == "power" and ports[1]["status"] is None  # not PDU_A's "10/10"
    assert ports[4]["name"] == "OPNsense"
    assert ports[4]["status"] == "idle"
    assert ports[4]["settings"] == "115200 8N1 ssh local"
    assert ports[3]["name"] == "22-4f-6e-p-3"


async def test_sessions_exclude_own(fw39):
    c, state = fw39
    data = await c.fetch_all()
    # Fixture sessions are from 192.0.2.10, not the integration's address
    assert len(data.sessions) == 2
    assert data.sessions[0]["creation_time"] == "Sat 28 Nov 2026 11:54:25 PM EST"


async def test_outlet_control(fw39):
    c, state = fw39
    await c.connect()
    await c.outlet_action("PDU_B", 7, "on")
    assert state.pdu_outlets["PDU_B"][7][1] is True
    await c.outlet_action("PDU_B", 7, "off")
    assert state.pdu_outlets["PDU_B"][7][1] is False
    assert ("/access/PDU_B", "off 7") in state.commands
    # Firmware 3.9 asks "(yes, no)" before switching; we answered yes each time.
    assert state.confirmations == ["yes", "yes"]
    # And the session is still in sync for the next poll.
    assert (await c.fetch_all()).pdus["PDU_B"]["outlets"][7]["state"] is False


async def test_bell_after_prompt(fw39):
    """The ACS sometimes rings the bell right after the prompt (seen on HA boot)."""
    c, state = fw39
    state.bell = True
    data = await c.fetch_all()
    assert data.system["firmware"].startswith("3.9.0.4")
    assert len(data.pdus["PDU_A"]["outlets"]) == 10


async def test_startup_glitch(fw39):
    """Stray second prompt + dropped early keystrokes right after the CLI starts."""
    c, state = fw39
    state.startup_glitch = True
    state.bell = True
    data = await c.fetch_all()
    assert data.system["serial_number"] == "0520999999"
    assert len(data.ports) == 48


async def test_retry_after_drop_redoes_cd(fw39):
    """A reconnect lands at /; the retried show must cd back first."""
    c, state = fw39
    await c.connect()
    await c.show("/power_management/pdus")
    c._conn.abort()
    out = await c.show("/system/information")
    assert "firmware: 3.9.0.4" in out


async def test_unexpected_confirmation_is_declined(fw39):
    """A confirmation outside an outlet command gets 'no', never 'yes'."""
    c, state = fw39
    await c.connect()
    async with c._lock:
        await c._cd("/access/PDU_A")
        await c._run_locked("off 3")  # not via outlet_action: confirm=False
    assert state.confirmations == ["no"]
    assert state.pdu_outlets["PDU_A"][3][1] is True
