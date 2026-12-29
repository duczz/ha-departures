"""Tests for the line selection of the options flow."""

from unittest.mock import Mock

import pytest

from custom_components.ha_departures.api.data_classes import Line, TransportMode
from custom_components.ha_departures.config_flow import (
    DeparturesFlowHandler,
    DeparturesOptionsFlowHandler,
    StopNotFoundError,
    _extract_lines_from_stop_times,
    _fetch_lines,
    _line_label,
    _preselect_lines,
)
from custom_components.ha_departures.const import CONF_LINES

RAIL = TransportMode.REGIONAL_RAIL
BUS = TransportMode.BUS


def _line(route_id, name="RE3", direction="0", mode=RAIL, route_type=None):
    return Line(
        route_id=route_id,
        direction_id=direction,
        head_sign="München Hbf",
        route_short_name=name,
        mode=mode,
        route_type=route_type,
    )


STORED_RE3 = _line("de-DELFI_de:beg:RE3:_100")
API_RE3 = _line("de-DELFI_de:beg:RE3:_106", route_type=106)


@pytest.fixture(autouse=True)
def remove_sensors(monkeypatch):
    """Replace what needs a real Home Assistant, see test_stable_sensors for that."""
    remove = Mock()
    module = "custom_components.ha_departures.config_flow"
    monkeypatch.setattr(f"{module}._remove_sensors", remove)
    monkeypatch.setattr(f"{module}.async_get_clientsession", Mock())
    return remove


def test_extract_lines_keeps_route_type():
    """Lines from the API carry the route type, it is not stored."""
    lines = _extract_lines_from_stop_times(
        {
            "stopTimes": [
                {
                    "routeId": "de-DELFI_de:beg:RE3:_106",
                    "directionId": "0",
                    "headsign": "München Hbf",
                    "routeShortName": "RE3",
                    "mode": "REGIONAL_RAIL",
                    "routeType": 106,
                }
            ]
        }
    )

    assert lines[0].route_type == 106
    assert "route_type" not in lines[0].to_dict()


def test_exact_line_is_preselected():
    """A line whose route ID is offered as stored is preselected and kept."""
    stored = _line(API_RE3.route_id)
    stored.head_sign = "Ingolstadt"
    defaults, keep = _preselect_lines([stored], [API_RE3])

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert keep["de-DELFI_de:beg:RE3:_106---0"] is stored


def test_prefixless_line_is_preselected_and_kept():
    """Old IDs without feed prefix are found, the stored line is kept."""
    stored = _line("de:beg:RE3:_106")
    defaults, keep = _preselect_lines([stored], [API_RE3])

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert keep == {"de-DELFI_de:beg:RE3:_106---0": stored}


def test_changed_route_type_is_preselected_and_kept():
    """A line whose route type suffix changed is preselected, the stored line is kept."""
    defaults, keep = _preselect_lines([STORED_RE3], [API_RE3])

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert keep == {"de-DELFI_de:beg:RE3:_106---0": STORED_RE3}
    assert keep["de-DELFI_de:beg:RE3:_106---0"].route_id == "de-DELFI_de:beg:RE3:_100"


def test_changed_notation_is_preselected_and_kept():
    """A "|" became "_": the line stays selected with its stored route ID."""
    stored = _line("de-DELFI_de:mvv:60-607|607|Bus:1_3", name="607", mode=BUS)
    offered = _line(
        "de-DELFI_de:mvv:60-607_607_Bus:1_3", name="607", mode=BUS, route_type=3
    )

    value = f"{offered.route_id}---0"
    assert _preselect_lines([stored], [offered]) == ([value], {value: stored})


def test_confirmed_route_is_preselected_and_kept():
    """A route confirmed in a repair stays selected, saving keeps it."""
    stored = _line("de-DELFI_1_3", name="607", mode=BUS)
    stored.api_route_id = "de-DELFI_2_3"
    offered = _line("de-DELFI_2_3", name="607", mode=BUS, route_type=3)

    defaults, keep = _preselect_lines([stored], [offered])

    assert defaults == ["de-DELFI_2_3---0"]
    assert keep["de-DELFI_2_3---0"].to_dict()["api_route_id"] == "de-DELFI_2_3"
    assert Line.from_dict(stored.to_dict()).api_route_id == "de-DELFI_2_3"


def test_train_line_is_not_preselected_as_bus():
    """A replacement bus of the same name is no successor of a train line."""
    bus = _line("de-DELFI_de:beg:RE3:_3", mode=BUS, route_type=3)
    defaults, keep = _preselect_lines([STORED_RE3], [bus])

    assert defaults == []
    assert keep == {}


@pytest.mark.parametrize(
    "available",
    [
        _line("de-DELFI_de:beg:RE3:_106", direction="1", route_type=106),
        _line("de-DELFI_de:beg:RE3:_106", name="RE30", route_type=106),
        _line("vbb_de:beg:RE3:_106", route_type=106),
    ],
    ids=["other-direction", "other-name", "other-feed"],
)
def test_changed_route_type_needs_same_line(available):
    """Direction, short name and the DELFI feed must match."""
    assert _preselect_lines([STORED_RE3], [available]) == ([], {})


def test_changed_route_type_needs_reported_route_type():
    """The route type the API reports for the offered line decides, not its ID."""
    offered = _line("de-DELFI_de:beg:RE3:_106", route_type=100)

    assert _preselect_lines([STORED_RE3], [offered]) == ([], {})


def test_prefixless_line_wins_over_changed_line():
    """A prefixless stored line is found, the changed duplicate is not added."""
    prefixless = _line("de:beg:RE3:_106")

    for selected in ([STORED_RE3, prefixless], [prefixless, STORED_RE3]):
        defaults, keep = _preselect_lines(selected, [API_RE3])

        assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
        assert keep == {"de-DELFI_de:beg:RE3:_106---0": prefixless}


def test_changed_line_does_not_take_a_configured_line():
    """An offered line that is configured itself is not taken by another line."""
    configured_106 = _line("de-DELFI_de:beg:RE3:_106")
    defaults, keep = _preselect_lines([STORED_RE3, configured_106], [API_RE3])

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert keep == {"de-DELFI_de:beg:RE3:_106---0": configured_106}


def _flow(selected, available):
    entry = Mock(
        options={CONF_LINES: [x.to_dict() for x in selected]},
        data={},
    )
    flow = DeparturesOptionsFlowHandler(entry)
    flow.flow_id = "flow"
    flow.handler = "ha_departures"
    flow.hass = Mock()
    flow.hass.config_entries.async_get_known_entry.return_value = Mock(data={})
    flow._lines_available = available
    return flow


async def test_saving_keeps_stored_route_id():
    """Saving with the changed line selected keeps the stored line (same unique ID)."""
    other = _line("de-DELFI_de:beg:RE2:_106", name="RE2", route_type=106)
    flow = _flow([STORED_RE3], [API_RE3, other])
    flow._lines_kept = {"de-DELFI_de:beg:RE3:_106---0": STORED_RE3}

    result = await flow.async_step_init(
        {CONF_LINES: ["de-DELFI_de:beg:RE3:_106---0", "de-DELFI_de:beg:RE2:_106---0"]}
    )

    assert [x["route_id"] for x in result["data"][CONF_LINES]] == [
        "de-DELFI_de:beg:RE3:_100",
        "de-DELFI_de:beg:RE2:_106",
    ]


async def test_saving_unchanged_changed_line_reports_no_changes():
    """Leaving the preselected changed line as it is changes nothing."""
    flow = _flow([STORED_RE3], [API_RE3])
    flow._lines_kept = {"de-DELFI_de:beg:RE3:_106---0": STORED_RE3}

    result = await flow.async_step_init({CONF_LINES: ["de-DELFI_de:beg:RE3:_106---0"]})

    assert result["type"] == "abort"


async def test_deselecting_changed_line_removes_it(remove_sensors):
    """Deselecting the changed line removes it like any other line."""
    other = _line("de-DELFI_de:beg:RE2:_106", name="RE2", route_type=106)
    flow = _flow([STORED_RE3, other], [API_RE3, other])
    flow._lines_kept = {"de-DELFI_de:beg:RE3:_106---0": STORED_RE3}

    result = await flow.async_step_init({CONF_LINES: ["de-DELFI_de:beg:RE2:_106---0"]})

    # the sensors have the stored route ID
    assert remove_sensors.call_args.args[2] == [STORED_RE3]

    assert [x["route_id"] for x in result["data"][CONF_LINES]] == [
        "de-DELFI_de:beg:RE2:_106"
    ]


async def test_open_and_save_keeps_changed_line(monkeypatch):
    """Opening the options preselects the changed line, saving keeps its stored ID."""

    async def fetch(*_args, **_kwargs):
        return [API_RE3]

    monkeypatch.setattr(
        "custom_components.ha_departures.config_flow._fetch_lines", fetch
    )
    flow = _flow([STORED_RE3], [STORED_RE3])

    form = await flow.async_step_init()
    defaults = next(
        key.default() for key in form["data_schema"].schema if key == CONF_LINES
    )
    result = await flow.async_step_init({CONF_LINES: defaults})

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert result["type"] == "abort"


def test_same_line_stored_twice_is_preselected_once():
    """A line stored with and without feed prefix gives one preselected value."""
    defaults, keep = _preselect_lines([_line("de:beg:RE3:_106"), API_RE3], [API_RE3])

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert keep == {"de-DELFI_de:beg:RE3:_106---0": API_RE3}


@pytest.mark.parametrize(
    ("line", "label"),
    [
        (API_RE3, "🚆 RE3 - München Hbf"),
        (_line("x_3", name="RB45", mode=BUS, route_type=3), "🚌 RB45 - München Hbf"),
        (
            _line(
                "x_101",
                name="ICE 25",
                mode=TransportMode.HIGHSPEED_RAIL,
                route_type=101,
            ),
            "🚄 ICE 25 - München Hbf",
        ),
        # the route type of the route decides, not the mode of a single trip
        (
            _line("x_106", mode=TransportMode.HIGHSPEED_RAIL, route_type=106),
            "🚆 RE3 - München Hbf",
        ),
        # without route type the mode is used
        (_line("x", name="607", mode=BUS), "🚌 607 - München Hbf"),
        (_line("x", mode=TransportMode.TRAM), "🚊 RE3 - München Hbf"),
        # METRO is the old API name of SUBURBAN, not a subway
        (_line("x", name="S1", mode=TransportMode.METRO), "🚆 S1 - München Hbf"),
        (_line("x", name="RUF", mode=TransportMode.ODM), "🚐 RUF - München Hbf"),
        # unknown kind of vehicle: no symbol
        (_line("x", mode=TransportMode.OTHER, route_type=1700), "RE3 - München Hbf"),
    ],
)
def test_line_label_shows_vehicle(line, label):
    """The selector shows the kind of vehicle in front of the line."""
    assert _line_label(line) == label


async def test_options_show_vehicle_symbol(monkeypatch):
    """Train and replacement bus of the same name differ in the options."""
    bus = _line("de-DELFI_2230866_3", name="RE3", mode=BUS, route_type=3)

    async def fetch(*_args, **_kwargs):
        return [API_RE3, bus]

    monkeypatch.setattr(
        "custom_components.ha_departures.config_flow._fetch_lines", fetch
    )
    flow = _flow([API_RE3], [API_RE3])

    form = await flow.async_step_init()
    selector = next(iter(form["data_schema"].schema.values()))
    labels = {o["value"]: o["label"] for o in selector.config["options"]}

    assert labels == {
        "de-DELFI_de:beg:RE3:_106---0": "🚆 RE3 - München Hbf",
        "de-DELFI_2230866_3---0": "🚌 RE3 - München Hbf",
    }


async def test_setup_shows_vehicle_symbol():
    """Adding a hub shows the kind of vehicle in front of the line, too."""
    bus = _line("de-DELFI_2230866_3", name="RE3", mode=BUS, route_type=3)
    flow = DeparturesFlowHandler()
    flow._lines = [API_RE3, bus]
    flow.flow_id = "flow"
    flow.handler = "ha_departures"

    form = await flow.async_step_lines()
    selector = next(iter(form["data_schema"].schema.values()))

    assert sorted(o["label"] for o in selector.config["options"]) == [
        "🚆 RE3 - München Hbf",
        "🚌 RE3 - München Hbf",
    ]


async def _open_options(monkeypatch, selected, available):
    """Open the options and return the flow, the preselection and the options."""

    async def fetch(*_args, **_kwargs):
        return available

    async def translations(*_args, **_kwargs):
        return {
            "component.ha_departures.selector.line_status.options.no_departures": (
                "derzeit keine Abfahrten"
            )
        }

    module = "custom_components.ha_departures.config_flow"
    monkeypatch.setattr(f"{module}._fetch_lines", fetch)
    monkeypatch.setattr(f"{module}.async_get_translations", translations)
    flow = _flow(selected, [])
    form = await flow.async_step_init()
    [(key, selector)] = form["data_schema"].schema.items()
    return flow, key.default(), selector.config["options"]


async def test_line_without_departures_stays_selected(monkeypatch):
    """A school bus is kept during the holidays, wherever it is in the list."""
    school = _line("de-DELFI_de:mvv:60-E07|E07|Bus:1_3", name="E07", mode=BUS)
    flow, defaults, options = await _open_options(
        monkeypatch, [school, API_RE3], [API_RE3]
    )
    value = f"{school.route_id}---0"

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0", value]
    assert options[-1] == {
        "value": value,
        "label": "🚌 E07 - München Hbf (derzeit keine Abfahrten)",
    }
    assert (await flow.async_step_init({CONF_LINES: defaults}))["type"] == "abort"


async def test_line_without_departures_can_be_removed(monkeypatch):
    """It is only removed if the user deselects it, other changes keep it."""
    school = _line("de-DELFI_1_3", name="E07", mode=BUS)
    new = _line("de-DELFI_de:beg:RE2:_106", name="RE2", route_type=106)
    available = [API_RE3, new]
    re3, re2 = (f"{x.route_id}---0" for x in available)

    flow, defaults, _ = await _open_options(monkeypatch, [school, API_RE3], available)
    result = await flow.async_step_init({CONF_LINES: [*defaults, re2]})
    assert {x["route_short_name"] for x in result["data"][CONF_LINES]} == {
        "E07",
        "RE3",
        "RE2",
    }

    flow, _, _ = await _open_options(monkeypatch, [school, API_RE3], available)
    result = await flow.async_step_init({CONF_LINES: [re3]})
    assert [x["route_short_name"] for x in result["data"][CONF_LINES]] == ["RE3"]


async def test_no_line_is_lost_if_the_api_fails(monkeypatch):
    """Without any line from the API all configured ones stay selected."""
    _, defaults, _ = await _open_options(monkeypatch, [API_RE3, STORED_RE3], [])

    assert len(defaults) == 2


async def test_prefixless_line_is_not_reported_as_missing(monkeypatch):
    """A line found with the feed prefix added is not offered twice."""
    stored = _line("de:beg:RE3:_106")
    _, defaults, options = await _open_options(monkeypatch, [stored], [API_RE3])

    assert defaults == ["de-DELFI_de:beg:RE3:_106---0"]
    assert len(options) == 1


async def test_fetch_lines_uses_next_feed_year_if_stop_is_gone(monkeypatch):
    """Is the feed of the stored stop ID gone, the one of the new year is asked."""
    asked = []

    async def request(_api, _command, params):
        asked.append(params["stopId"])
        if "-2099_" in params["stopId"]:
            return {
                "stopTimes": [
                    {
                        "routeId": "at-X-2099_1",
                        "directionId": "0",
                        "mode": "BUS",
                        "routeShortName": "500",
                        "place": {"stopId": "at-X-2099_at:1:1"},
                    }
                ]
            }
        raise StopNotFoundError

    module = "custom_components.ha_departures.config_flow"
    monkeypatch.setattr(f"{module}._send_api_request", request)
    monkeypatch.setattr(f"{module}.dt_util.now", lambda: Mock(year=2098))

    assert len(await _fetch_lines(["at-X-2097_at:1"])) == 1
    assert asked == ["at-X-2097_at:1", "at-X-2098_at:1", "at-X-2099_at:1"]


async def test_fetch_lines_skips_stops_of_an_earlier_response(monkeypatch):
    """Platforms whose departures were already reported need no request."""
    asked = []

    async def request(_api, _command, params):
        asked.append(params["stopId"])
        platforms = {"x_1:1": ["x_1:1", "x_1:2"], "x_9": ["x_9:1"]}[params["stopId"]]
        return {
            "stopTimes": [
                {
                    "routeId": p,
                    "directionId": "0",
                    "mode": "BUS",
                    "place": {"stopId": p},
                }
                for p in platforms
            ]
        }

    module = "custom_components.ha_departures.config_flow"
    monkeypatch.setattr(f"{module}._send_api_request", request)

    lines = await _fetch_lines(["x_1:1", "x_1:2", "x_1:2_G", "x_9", "x_9:4"])

    assert asked == ["x_1:1", "x_9"]
    assert {x.route_id for x in lines} == {"x_1:1", "x_1:2", "x_9:1"}


async def test_duplicate_of_a_line_keeps_its_sensors(monkeypatch, remove_sensors):
    """A line stored twice is only shown once, the user did not deselect it."""
    new = _line("de-DELFI_de:beg:RE2:_106", name="RE2", route_type=106)
    flow, defaults, _ = await _open_options(
        monkeypatch, [_line("de:beg:RE3:_106"), API_RE3], [API_RE3, new]
    )

    await flow.async_step_init({CONF_LINES: [*defaults, f"{new.route_id}---0"]})

    assert remove_sensors.call_args.args[2] == []


def test_unknown_mode_does_not_hide_the_other_lines():
    """A mode the integration does not know yet is shown without a symbol."""
    lines = _extract_lines_from_stop_times(
        {
            "stopTimes": [
                {"routeId": "x_1", "directionId": "0", "mode": "HYPERLOOP"},
                {"routeId": "x_2", "directionId": "0", "mode": "BUS"},
            ]
        }
    )

    assert {x.route_id: x.mode for x in lines} == {
        "x_1": TransportMode.UNKNOWN,
        "x_2": TransportMode.BUS,
    }
