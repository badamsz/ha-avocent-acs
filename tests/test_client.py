import asyncio

import pytest

import mock_acs
from acs_standalone import client as acs_client
from acs_standalone import parsers


@pytest.fixture
async def acs():
    server, state, port = await mock_acs.start()
    c = acs_client.AcsClient("127.0.0.1", "admin", "avocent", port, command_timeout=5)
    yield c, state
    await c.close()
    server.close()


async def test_fetch_all(acs):
    c, state = acs
    fp = await c.connect()
    assert fp.startswith("SHA256:")
    data = await c.fetch_all()

    assert data.system["type"] == "ACS6048"
    assert data.system["firmware"] == "3.6.0.11"
    assert parsers.parse_uptime(data.system["uptime"]) == 12 * 86400 + 3 * 3600 + 4 * 60 + 5
    assert data.system["power_supply_1"] == "on"
    assert data.usage["memory_used_pct"] == pytest.approx(39.9, 0.1)

    assert len(data.sessions) == 2
    assert len(data.ports) == 48  # paged output fully read
    assert data.ports[2]["name"] == "core-switch-01"
    assert data.ports[2]["status"] == "In-Use"
    assert data.ports[2]["users"] == ["brian"]
    assert data.ports[1]["status"] == "Idle"
    assert data.ports[47]["profile"] == "power"

    pdu = data.pdus["PM8_1"]
    assert pdu["readings"]["current"] == 3.2
    assert pdu["readings"]["power"] == 690
    assert pdu["readings"]["temperature"] == 31.5
    assert len(pdu["outlets"]) == 8
    assert pdu["outlets"][1]["name"] == "nas"
    assert pdu["outlets"][1]["state"] is True
    assert pdu["outlets"][2]["state"] is False
    assert pdu["outlets"][1]["locked"] is False


async def test_outlet_control(acs):
    c, state = acs
    await c.connect()
    await c.outlet_action("PM8_1", 2, "on")
    assert state.outlets[2][1] is True
    await c.outlet_action("PM8_1", 2, "off")
    assert state.outlets[2][1] is False
    await c.outlet_action("PM8_1", 3, "lock")
    assert 3 in state.locked
    with pytest.raises(acs_client.AcsCommandError):
        await c.outlet_action("PM8_1", 3, "off")
    data = await c.fetch_all()
    assert data.pdus["PM8_1"]["outlets"][3]["locked"] is True


async def test_rejects_unsafe_ids(acs):
    c, _ = acs
    with pytest.raises(ValueError):
        await c.outlet_action("PM8_1; reboot", 1, "on")
    with pytest.raises(ValueError):
        await c.outlet_action("PM8_1", 1, "reboot")


async def test_bad_password():
    server, _, port = await mock_acs.start()
    c = acs_client.AcsClient("127.0.0.1", "admin", "wrong", port)
    with pytest.raises(acs_client.AcsAuthError):
        await c.connect()
    server.close()


async def test_host_key_pinning():
    server, _, port = await mock_acs.start()
    c = acs_client.AcsClient("127.0.0.1", "admin", "avocent", port, fingerprint="SHA256:nope")
    with pytest.raises(acs_client.AcsHostKeyError):
        await c.connect()
    server.close()


async def test_reconnects_after_drop(acs):
    c, _ = acs
    await c.connect()
    c._conn.abort()  # simulate the ACS idle-timing us out
    await asyncio.sleep(0.1)
    data = await c.fetch_all()
    assert data.system["type"] == "ACS6048"


async def test_raw_dump(acs):
    c, _ = acs
    await c.connect()
    dump = await c.raw_dump()
    assert "PM8_1" in dump["/power_management/pdus"]
    assert "/power_management/pdus/PM8_1/outlets" in dump
