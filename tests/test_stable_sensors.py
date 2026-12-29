"""Tests for sensors that survive changes of a hub, and for the dialogs."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import ClientError, ClientResponseError
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_departures.const import (
    CONF_AVAILABLE_LINES,
    CONF_LINES,
    CONF_STOP_IDS,
    CONF_STOP_NAME,
    DOMAIN,
)

from .test_repairs import STOP, _departure, _line

LINE_A = "de-DELFI_1_3"
LINE_B = "de-DELFI_2_3"
SUFFIXES = ("", "-expected", "-delay")


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components."""


@pytest.fixture
def api():
    """Mock the API for the coordinator and the dialogs."""
    with patch(
        "custom_components.ha_departures.api.motis_api.MotisApi.get", new=AsyncMock()
    ) as get:
        get.return_value = {"stopTimes": [_departure(LINE_A)]}
        yield get


def _entry(hass: HomeAssistant, *lines: dict, **kwargs) -> MockConfigEntry:
    kwargs = {"title": "Hub", "version": 2, "minor_version": 1, **kwargs}
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_STOP_IDS: [STOP], **kwargs.pop("data", {})},
        options={CONF_LINES: list(lines)},
        **kwargs,
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return result


def _sensors(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    """Return the unique ID per entity ID."""
    return {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }


def _register_old(hass, entry, key: str) -> dict[str, str]:
    """Register the sensors of a line as version 4.0.1 did."""
    return {
        suffix: er.async_get(hass)
        .async_get_or_create("sensor", DOMAIN, f"{key}{suffix}", config_entry=entry)
        .entity_id
        for suffix in SUFFIXES
    }


async def _save_options(hass, entry, *route_ids: str) -> dict:
    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_LINES: [f"{x}---0" for x in route_ids]}
    )
    await hass.async_block_till_done()
    return result


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


async def test_migration_keeps_sensors_in_use(hass, api):
    """The sensors in use keep their entity IDs, orphaned ones stay as they are."""
    entry = _entry(
        hass, _line(LINE_A), minor_version=0, data={CONF_AVAILABLE_LINES: []}
    )
    orphans = _register_old(hass, entry, f"old-name-{LINE_A}-0-altstadt")
    used = _register_old(hass, entry, f"hub-{LINE_A}-0-altstadt")

    assert await _setup(hass, entry)

    sensors = _sensors(hass, entry)
    for suffix in SUFFIXES:
        assert sensors[used[suffix]] == f"{entry.entry_id}-{LINE_A}-0{suffix}"
        assert sensors[orphans[suffix]] == f"old-name-{LINE_A}-0-altstadt{suffix}"
        assert hass.states.get(used[suffix]).state != "unavailable"

    assert len(sensors) == 7
    assert entry.minor_version == 1
    assert CONF_AVAILABLE_LINES not in entry.data


async def test_hubs_with_similar_names(hass, api):
    """The second hub had no sensors, because the unique IDs were the same."""
    first = _entry(hass, _line(LINE_A), title="Foo Bar", minor_version=0)
    second = _entry(hass, _line(LINE_A), title="Foo-Bar", minor_version=0)
    used = _register_old(hass, first, f"foo-bar-{LINE_A}-0-altstadt")

    # Setting up one entry sets up all entries of the integration
    assert await _setup(hass, second)

    assert set(used.values()) < set(_sensors(hass, first))
    assert len(_sensors(hass, first)) == len(_sensors(hass, second)) == 4


async def test_entry_of_old_version_is_not_migrated(hass, api):
    """Hubs of the integration before the Transitous API can not be used."""
    entry = _entry(hass, _line(LINE_A), version=1)

    assert not await _setup(hass, entry)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


# ---------------------------------------------------------------------------
# Changes of a hub
# ---------------------------------------------------------------------------


async def test_renaming_the_hub_keeps_sensors(hass, api):
    """A new name of the hub does not replace its sensors."""
    entry = _entry(hass, _line(LINE_A))
    await _setup(hass, entry)
    before = _sensors(hass, entry)

    hass.config_entries.async_update_entry(entry, title="New name")
    await hass.async_block_till_done()

    assert _sensors(hass, entry) == before
    assert all(hass.states.get(x).state != "unavailable" for x in before)


async def test_adding_a_line_keeps_the_other_sensors(hass, api):
    """The next trip has another destination: the configured line stays as it is."""
    stored = _line(LINE_A, api_route_id="de-DELFI_9_3")
    entry = _entry(hass, stored)
    await _setup(hass, entry)
    before = _sensors(hass, entry)
    api.return_value = {
        "stopTimes": [
            _departure(LINE_A, headsign="Betriebshof"),
            _departure(LINE_A),
            _departure(LINE_B, name="608"),
        ]
    }

    await _save_options(hass, entry, LINE_A, LINE_B)

    assert entry.options[CONF_LINES][0] == stored
    assert len(entry.options[CONF_LINES]) == 2
    assert before.items() < _sensors(hass, entry).items()
    assert all(hass.states.get(x).state != "unavailable" for x in before)


# ---------------------------------------------------------------------------
# Options dialog
# ---------------------------------------------------------------------------


async def test_opening_the_options_does_not_reload(hass, api):
    """Only saving changes something, even if there are new lines."""
    entry = _entry(hass, _line(LINE_A))
    await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    api.return_value = {
        "stopTimes": [
            _departure(LINE_A, headsign="Betriebshof"),
            _departure(LINE_B, name="608"),
        ]
    }

    form = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.async_block_till_done()

    options = form["data_schema"].schema[CONF_LINES].config["options"]
    # the configured line is shown with the destination of its sensors
    assert {x["label"] for x in options} == {"🚌 607 - Altstadt", "🚌 608 - Altstadt"}
    assert not form["errors"]
    assert entry.runtime_data.coordinator is coordinator


async def test_options_during_an_api_outage(hass, api):
    """The outage is shown, the hub goes on with its cached data."""
    entry = _entry(hass, _line(LINE_A))
    await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    api.side_effect = ClientError("down")

    form = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.async_block_till_done()

    assert form["errors"] == {"base": "connection_failed"}
    assert form["data_schema"].schema[CONF_LINES].config["options"] == [
        {"value": f"{LINE_A}---0", "label": "🚌 607 - Altstadt"}
    ]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator is coordinator


async def test_empty_selection_is_rejected(hass, api):
    """A hub needs a line, the form can be sent again."""
    entry = _entry(hass, _line(LINE_A))
    await _setup(hass, entry)

    result = await _save_options(hass, entry)
    assert result["type"] == "form"
    assert result["errors"] == {CONF_LINES: "no_line_selected"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_LINES: [f"{LINE_A}---0"]}
    )
    assert result["reason"] == "no_changes_configured"
    assert entry.options[CONF_LINES] == [_line(LINE_A)]


# ---------------------------------------------------------------------------
# Setup dialog
# ---------------------------------------------------------------------------


async def _choose_stop(hass, api, response) -> dict:
    api.side_effect = None
    api.return_value = [{"stopId": STOP, "name": "Altstadt", "lat": 48.5, "lon": 12.1}]
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    form = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {"location": {"latitude": 48.5, "longitude": 12.1, "radius": 500}},
    )
    assert form["step_id"] == "stop"
    api.side_effect = [response]
    return await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_STOP_NAME: "Altstadt"}
    )


async def test_setup_offers_only_lines_of_the_stop(hass, api):
    """Lines of a stop the API considers equivalent would never show departures."""
    other_stop = _departure(LINE_B, name="608", stop_id="de-DELFI_de:09261:80")

    form = await _choose_stop(
        hass, api, {"stopTimes": [other_stop, _departure(LINE_A)]}
    )

    assert form["step_id"] == "lines"
    options = form["data_schema"].schema[CONF_LINES].config["options"]
    assert [x["value"] for x in options] == [f"{LINE_A}---0"]


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (ClientError("down"), "connection_failed"),
        (ClientResponseError(Mock(), (), status=500), "invalid_api_response"),
        ({"stopTimes": []}, "no_lines_found"),
    ],
)
async def test_setup_without_lines_can_be_repeated(hass, api, response, error):
    """Without lines the stop is asked again, instead of an empty selection."""
    form = await _choose_stop(hass, api, response)

    assert form["step_id"] == "stop"
    assert form["errors"] == {CONF_STOP_NAME: error}

    api.side_effect = [{"stopTimes": [_departure(LINE_A)]}]
    form = await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_STOP_NAME: "Altstadt"}
    )
    assert form["step_id"] == "lines"


# ---------------------------------------------------------------------------
# Removed lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("loaded", [True, False])
async def test_deselected_line_loses_its_sensors(hass, api, loaded):
    """Only the sensors of the deselected line are deleted, even in an outage."""
    entry = _entry(hass, _line(LINE_A), _line(LINE_B))
    orphan = _register_old(hass, entry, f"old-name-{LINE_B}-0-altstadt")
    await _setup(hass, entry)
    before = _sensors(hass, entry)

    if not loaded:
        api.side_effect = ClientError()
        await hass.config_entries.async_reload(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY

    await _save_options(hass, entry, LINE_A)

    removed = {k: v for k, v in before.items() if k not in _sensors(hass, entry)}
    assert set(removed.values()) == {
        f"{entry.entry_id}-{LINE_B}-0{suffix}" for suffix in SUFFIXES
    }
    assert set(orphan.values()) < set(_sensors(hass, entry))
    assert all(hass.states.get(entity_id) is None for entity_id in removed)


async def test_line_selected_again_gets_its_sensors_back(hass, api):
    """Home Assistant restores the entity ID the user gave the sensor."""
    api.return_value = {"stopTimes": [_departure(LINE_A), _departure(LINE_B)]}
    entry = _entry(hass, _line(LINE_A), _line(LINE_B))
    await _setup(hass, entry)
    registry = er.async_get(hass)
    unique_id = f"{entry.entry_id}-{LINE_B}-0"
    registry.async_update_entity(
        registry.async_get_entity_id("sensor", DOMAIN, unique_id),
        new_entity_id="sensor.my_bus",
        name="My bus",
    )

    await _save_options(hass, entry, LINE_A)
    assert registry.async_get("sensor.my_bus") is None

    await _save_options(hass, entry, LINE_A, LINE_B)
    assert registry.async_get("sensor.my_bus").unique_id == unique_id
    assert registry.async_get("sensor.my_bus").name == "My bus"


# ---------------------------------------------------------------------------
# Attributes
# ---------------------------------------------------------------------------


async def test_attribution_and_recorded_attributes(hass, api):
    """The data sources are linked, the list of departures is not recorded."""
    entry = _entry(hass, _line(LINE_A))
    await _setup(hass, entry)

    for entity_id, unique_id in _sensors(hass, entry).items():
        if not unique_id.endswith("last-update"):
            attribution = hass.states.get(entity_id).attributes["attribution"]
            assert "https://transitous.org/sources/" in attribution

    state = hass.states.get("sensor.hub_607_altstadt")
    assert state.attributes["times"]
    assert "times" in state.state_info["unrecorded_attributes"]
