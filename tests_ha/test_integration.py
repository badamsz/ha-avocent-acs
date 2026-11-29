"""End-to-end: HA config flow + entities against the fake ACS over real SSH."""

import pytest
from pytest_socket import socket_allow_hosts
from homeassistant import config_entries
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import mock_acs
from custom_components.avocent_acs.const import CONF_FINGERPRINT, DOMAIN


@pytest.fixture(autouse=True)
def expected_lingering_timers() -> bool:
    return True


@pytest.fixture
async def fake_acs(socket_enabled):
    socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    server, state, port = await mock_acs.start()
    yield state, port
    server.close()


async def _setup(hass: HomeAssistant, port: int):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1", "port": port, "username": "admin", "password": "avocent", "legacy_algorithms": False},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return result


async def test_bad_password(hass: HomeAssistant, fake_acs):
    _, port = fake_acs
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": port, "username": "admin", "password": "nope"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_full_setup_and_control(hass: HomeAssistant, fake_acs):
    state, port = fake_acs
    result = await _setup(hass, port)
    assert result["title"] == "acs6048-lab"
    assert result["data"][CONF_FINGERPRINT].startswith("SHA256:")
    entry = result["result"]
    assert entry.unique_id == "0520123456"

    reg = er.async_get(hass)
    ids = {e.unique_id: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}

    def st(uid):
        return hass.states.get(ids[uid])

    assert st("0520123456_firmware").state == "3.6.0.11"
    assert st("0520123456_active_sessions").state == "2"
    assert st("0520123456_ports_in_use").state == "1"
    assert float(st("0520123456_memory_used").state) == pytest.approx(39.9, 0.1)
    assert st("0520123456_psu_1").state == STATE_ON
    assert st("0520123456_psu_2").state == STATE_OFF

    port2 = st("0520123456_port_2")
    assert port2.state == "in_use"
    assert port2.attributes["users"] == ["brian"]
    assert "core-switch-01" in port2.attributes["friendly_name"]
    # non-CAS ports are created but disabled by default
    assert reg.async_get(ids["0520123456_port_10"]).disabled_by is not None

    assert float(st("0520123456_pdu_PM8_1_power").state) == 690
    assert float(st("0520123456_pdu_PM8_1_current").state) == 3.2
    assert float(st("0520123456_pdu_PM8_1_temperature").state) == 31.5

    outlet2 = ids["0520123456_pdu_PM8_1_outlet_2"]
    assert hass.states.get(outlet2).state == STATE_OFF
    assert "nas" in hass.states.get(ids["0520123456_pdu_PM8_1_outlet_1"]).attributes["friendly_name"]

    await hass.services.async_call("switch", "turn_on", {"entity_id": outlet2}, blocking=True)
    await hass.async_block_till_done()
    assert state.outlets[2][1] is True
    assert hass.states.get(outlet2).state == STATE_ON

    await hass.services.async_call(
        "button", "press", {"entity_id": ids["0520123456_pdu_PM8_1_outlet_2_cycle"]}, blocking=True
    )
    assert any(cmd == "cycle 2" for _, cmd in state.commands)

    # Locked outlet -> HA surfaces an error instead of silently failing.
    state.locked.add(4)
    from homeassistant.exceptions import HomeAssistantError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("switch", "turn_on", {"entity_id": ids["0520123456_pdu_PM8_1_outlet_4"]}, blocking=True)

    # Diagnostics include raw CLI output and redact secrets.
    from custom_components.avocent_acs.diagnostics import async_get_config_entry_diagnostics
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"]["password"] == "**REDACTED**"
    assert "PM8_1" in diag["raw_cli_output"]["/power_management/pdus"]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_host_key_change_triggers_reauth(hass: HomeAssistant, fake_acs):
    _, port = fake_acs
    result = await _setup(hass, port)
    entry = result["result"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_FINGERPRINT: "SHA256:old"})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)
    flow = next(f for f in flows if f["context"]["source"] == "reauth")
    res = await hass.config_entries.flow.async_configure(flow["flow_id"], {"username": "admin", "password": "avocent"})
    assert res["type"] is FlowResultType.ABORT and res["reason"] == "reauth_successful"
    assert entry.data[CONF_FINGERPRINT] != "SHA256:old"


async def test_real_39_firmware_as_root(hass: HomeAssistant, fake_acs):
    """Matches the user's ACS6048: root login, two CLIs, 3.9 system info."""
    state, port = fake_acs
    state.use_fw39()
    state.cli_command, state.other_cli_command = "cli", "CLI"
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": port, "username": "root", "password": "avocent"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["title"] == "ACS6048"
    await hass.async_block_till_done()
    entry = result["result"]
    reg = er.async_get(hass)
    ids = {e.unique_id: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
    assert hass.states.get(ids["0520999999_firmware"]).state == "3.9.0.4"
    assert hass.states.get(ids["0520999999_psu_1"]).state == STATE_ON
    assert hass.states.get(ids["0520999999_psu_2"]).state == STATE_ON
    assert "0520999999_last_boot" not in ids

    def st(uid):
        return hass.states.get(ids[uid])

    # PDUs
    assert float(st("0520999999_pdu_PDU_A_current").state) == 2.9
    assert float(st("0520999999_pdu_PDU_A_voltage").state) == 120
    assert float(st("0520999999_pdu_PDU_A_temperature").state) == 35.0
    assert "0520999999_pdu_PDU_A_power" not in ids  # n/a on this PDU
    assert st("0520999999_pdu_PDU_A_alarm").state == STATE_OFF
    assert st("0520999999_pdu_PDU_A_current").attributes["outlets_on"] == 10
    sw = st("0520999999_pdu_PDU_A_outlet_6")
    assert sw.state == STATE_ON
    assert sw.attributes["friendly_name"] == "PDU_A Outlet 6 (UDM_Pro)"
    assert "0520999999_pdu_PDU_A_outlet_6_lock" not in ids
    # ACS auto-generated names (22-4f-6eP1_1_9) fall back to the outlet number
    assert st("0520999999_pdu_PDU_A_outlet_9").attributes["friendly_name"] == "PDU_A Outlet 9"
    assert st("0520999999_pdu_PDU_A_outlet_10").attributes["friendly_name"] == "PDU_A Outlet 10"  # PM10i reports no lock column

    # PDU devices hang off the console server device
    from homeassistant.helpers import device_registry as dr
    devreg = dr.async_get(hass)
    acs_dev = devreg.async_get_device(identifiers={(DOMAIN, "0520999999")})
    pdu_dev = devreg.async_get_device(identifiers={(DOMAIN, "0520999999_pdu_PDU_A")})
    assert acs_dev and pdu_dev and pdu_dev.via_device_id == acs_dev.id
    assert entry.runtime_data.parent_device_id == acs_dev.id

    # Ports: PDUs in /access must not leak into serial ports
    assert reg.async_get(ids["0520999999_port_1"]).disabled_by is not None  # power port
    assert st("0520999999_port_4").state == "idle"
    assert "OPNsense" in st("0520999999_port_4").attributes["friendly_name"]
    assert reg.async_get(ids["0520999999_port_3"]).disabled_by is not None  # default name
    assert st("0520999999_active_sessions").state == "2"

    # Switching an outlet on PDU_B goes through /access/PDU_B
    b7 = ids["0520999999_pdu_PDU_B_outlet_7"]
    assert hass.states.get(b7).state == STATE_OFF
    await hass.services.async_call("switch", "turn_on", {"entity_id": b7}, blocking=True)
    await hass.async_block_till_done()
    assert state.pdu_outlets["PDU_B"][7][1] is True
    assert hass.states.get(b7).state == STATE_ON
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cannot_connect_shows_reason(hass: HomeAssistant, fake_acs):
    state, port = fake_acs
    state.cli_command, state.other_cli_command = "nope", "CLI"
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": port, "username": "root", "password": "avocent"}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert "cli>" in result["description_placeholders"]["error"]
