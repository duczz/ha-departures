"""Tests for renamed lines: healing, repair issues and the fix flow."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import ClientResponseError
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_departures.const import (
    CONF_LINES,
    CONF_STOP_COORD,
    CONF_STOP_IDS,
    DOMAIN,
)
from custom_components.ha_departures.repairs import async_create_fix_flow

STOP = "de-DELFI_de:09261:79:0:79"
SENSOR = "sensor.hub_607_altstadt"


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components."""


def _departure(route_id, name="607", direction="0", **kwargs) -> dict:
    time = (dt_util.utcnow() + timedelta(hours=1)).isoformat()
    return {
        "routeId": route_id,
        "routeType": kwargs.get("route_type", 3),
        "routeShortName": name,
        "directionId": direction,
        "tripId": f"trip-{route_id}",
        "headsign": kwargs.get("headsign", "Altstadt"),
        "mode": kwargs.get("mode", "BUS"),
        "realTime": False,
        "place": {
            "stopId": kwargs.get("stop_id", STOP),
            "departure": time,
            "scheduledDeparture": time,
        },
    }


def _line(route_id, name="607", **extra) -> dict:
    return {
        "route_id": route_id,
        "direction_id": "0",
        "head_sign": "Altstadt",
        "route_short_name": name,
        "transport_mode": "BUS",
        **extra,
    }


@pytest.fixture
def api():
    """Mock the API, the test sets the departures."""
    with patch(
        "custom_components.ha_departures.coordinator.MotisApi.get", new=AsyncMock()
    ) as get:
        yield get


async def _setup(
    hass: HomeAssistant, *lines: dict, stop_id: str = STOP
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="Hub",
        data={CONF_STOP_IDS: [stop_id], CONF_STOP_COORD: [48.5, 12.1]},
        options={CONF_LINES: list(lines)},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _issues(hass) -> list[ir.IssueEntry]:
    return [i for (d, _), i in ir.async_get(hass).issues.items() if d == DOMAIN]


async def _start_flow(hass, issue):
    flow = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    flow.hass = hass
    flow.issue_id = issue.issue_id
    flow.data = issue.data
    flow.handler = DOMAIN
    flow.flow_id = "flow"
    return flow, await flow.async_step_init()


async def test_changed_notation_is_healed_without_issue(hass, api):
    """A "|" became "_": the sensor shows departures, nothing has to be confirmed."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_de:mvv:60-607_607_Bus:1_3")]}

    await _setup(hass, _line("de-DELFI_de:mvv:60-607|607|Bus:1_3"))

    assert len(hass.states.get(SENSOR).attributes["times"]) == 1
    assert _issues(hass) == []


async def test_confirming_new_route_keeps_sensors(hass, api):
    """An unknown change is reported; after confirming, the same sensor works."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_2_3")]}
    entry = await _setup(hass, _line("de-DELFI_1_3"))
    unique_id = er.async_get(hass).async_get(SENSOR).unique_id

    assert hass.states.get(SENSOR).attributes["times"] == []
    [issue] = _issues(hass)
    flow, form = await _start_flow(hass, issue)
    assert form["type"] == "form"

    result = await flow.async_step_confirm({"api_route_id": "de-DELFI_2_3"})
    await hass.async_block_till_done()

    assert result["type"] == "create_entry"
    assert entry.options[CONF_LINES] == [
        _line("de-DELFI_1_3", api_route_id="de-DELFI_2_3")
    ]
    assert len(hass.states.get(SENSOR).attributes["times"]) == 1
    assert er.async_get(hass).async_get(SENSOR).unique_id == unique_id
    assert (
        len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 4
    )
    assert _issues(hass) == []


@pytest.mark.parametrize(
    "departure",
    [
        _departure("de-DELFI_2_3", name="608"),
        _departure("de-DELFI_2_3", direction="1"),
        _departure("de-DELFI_2_106", mode="REGIONAL_RAIL", route_type=106),
        _departure("de-DELFI_2_3", stop_id="de-DELFI_de:09261:93:0:1"),
    ],
    ids=["name", "direction", "vehicle", "stop"],
)
async def test_other_routes_are_not_suggested(hass, api, departure):
    """A line that is just not running causes no issue."""
    api.return_value = {"stopTimes": [departure]}

    await _setup(hass, _line("de-DELFI_1_3"))

    assert _issues(hass) == []


async def test_route_of_another_configured_line_is_not_suggested(hass, api):
    """Two lines of the same name: one missing must not get the other's route."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_2_3")]}

    await _setup(hass, _line("de-DELFI_1_3"), _line("de-DELFI_2_3"))

    assert _issues(hass) == []


async def test_no_issue_after_incomplete_search(hass, api):
    """If further pages fail, the line may simply not be loaded yet."""
    api.side_effect = [
        {"stopTimes": [_departure("de-DELFI_2_3")], "nextPageCursor": "next"},
        TimeoutError(),
    ]

    await _setup(hass, _line("de-DELFI_1_3"))

    assert _issues(hass) == []


async def test_issue_disappears_when_line_is_back(hass, api):
    """The issue stays while the line is missing and goes when it is found."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_2_3")]}
    entry = await _setup(hass, _line("de-DELFI_1_3"))
    coordinator = entry.runtime_data.coordinator

    api.return_value = {"stopTimes": []}
    await coordinator.async_refresh()
    assert len(_issues(hass)) == 1

    api.return_value = {"stopTimes": [_departure("de-DELFI_1_3")]}
    await coordinator.async_refresh()
    assert _issues(hass) == []


async def test_ignored_issue_stays_ignored_after_reload(hass, api):
    """Reloading the hub must not bring back an issue the user ignored."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_2_3")]}
    entry = await _setup(hass, _line("de-DELFI_1_3"))
    [issue] = _issues(hass)
    ir.async_ignore_issue(hass, DOMAIN, issue.issue_id, True)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    [issue] = _issues(hass)
    assert issue.dismissed_version is not None


async def test_issue_is_removed_with_line_and_hub(hass, api):
    """Deselecting the line or deleting the hub removes the issue."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_2_3")]}
    entry = await _setup(hass, _line("de-DELFI_1_3"), _line("de-DELFI_9_3", "609"))
    assert len(_issues(hass)) == 1

    hass.config_entries.async_update_entry(
        entry, options={CONF_LINES: [_line("de-DELFI_9_3", "609")]}
    )
    await hass.async_block_till_done()
    assert _issues(hass) == []

    hass.config_entries.async_update_entry(
        entry, options={CONF_LINES: [_line("de-DELFI_1_3")]}
    )
    await hass.async_block_till_done()
    assert len(_issues(hass)) == 1

    await hass.config_entries.async_remove(entry.entry_id)
    assert _issues(hass) == []


async def test_flow_aborts_if_hub_is_not_loaded(hass, api):
    """Without a loaded hub there is nothing to choose from."""
    api.return_value = {"stopTimes": [_departure("de-DELFI_2_3")]}
    entry = await _setup(hass, _line("de-DELFI_1_3"))
    [issue] = _issues(hass)
    await hass.config_entries.async_unload(entry.entry_id)

    _, result = await _start_flow(hass, issue)

    assert result["type"] == "abort"
    assert result["reason"] == "hub_not_loaded"


@pytest.mark.parametrize("old_feed_is_gone", [False, True])
async def test_new_feed_year_is_healed(hass, api, old_feed_is_gone):
    """The feed of the next year: stop and line are still found."""
    year = dt_util.now().year
    old, new = f"at-X-Flex-{year}_", f"at-X-Flex-{year + 1}_"
    response = {"stopTimes": [_departure(f"{new}at:vor:607:", stop_id=f"{new}at:1:1")]}

    async def get(_command, params, **_kwargs):
        if old_feed_is_gone and params["stopId"].startswith(old):
            raise ClientResponseError(Mock(), (), status=404)
        return response

    api.side_effect = get
    await _setup(hass, _line(f"{old}at:vor:607:"), stop_id=f"{old}at:1:1")

    assert len(hass.states.get(SENSOR).attributes["times"]) == 1
    assert _issues(hass) == []
