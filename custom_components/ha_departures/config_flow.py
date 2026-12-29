"""Adds config flow for Public Transport Departures."""

import logging
from dataclasses import replace
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from aiohttp import ClientError, ClientResponseError, ClientSession
from homeassistant import config_entries
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    LocationSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util

from .api.data_classes import ApiCommand, Line, Stop, TransportMode
from .api.motis_api import MotisApi
from .const import (
    CONF_ERROR_CONNECTION_FAILED,
    CONF_ERROR_INVALID_RESPONSE,
    CONF_ERROR_NO_CHANGES_OPTIONS,
    CONF_ERROR_NO_LINE_SELECTED,
    CONF_ERROR_NO_LINES_FOUND,
    CONF_ERROR_NO_STOP_FOUND,
    CONF_HUB_NAME,
    CONF_LINES,
    CONF_LOCATION,
    CONF_STOP_COORD,
    CONF_STOP_IDS,
    CONF_STOP_NAME,
    DOMAIN,
    REQUEST_API_URL,
    VERSION,
)
from .helper import (
    bounding_box,
    changed_route_id_matches,
    feed_year_variants,
    is_same_route_id,
    line_unique_id,
    stop_id_matches,
    unique_stop_ids,
    vehicle_class,
)

_LOGGER = logging.getLogger(__name__)


class StopNotFoundError(ValueError):
    """The API does not know the requested stop (HTTP 404)."""


async def _send_api_request(api: MotisApi, command, params):
    error = CONF_ERROR_CONNECTION_FAILED

    try:
        return await api.get(command, params=params)
    except ClientResponseError as e:
        if e.status == 404:
            raise StopNotFoundError(CONF_ERROR_INVALID_RESPONSE) from e
        error = CONF_ERROR_INVALID_RESPONSE
        _LOGGER.error("Client response failty. Error: %s", str(e))
    except (ClientError, TimeoutError) as e:
        _LOGGER.error("Client error occured. Error: %s", str(e))
        error = CONF_ERROR_CONNECTION_FAILED

    raise ValueError(error)


def _extract_lines_from_stop_times(
    stop_times_data: dict[str, Any], unique: bool = True
) -> list[Line]:
    """Extract unique lines from stop times data."""
    lines: list[Line] = []

    for stop_time in stop_times_data.get("stopTimes", []):
        line = Line(
            route_id=stop_time.get("routeId"),
            direction_id=stop_time.get("directionId"),
            head_sign=stop_time.get("headsign"),
            route_short_name=stop_time.get("routeShortName"),
            mode=TransportMode(stop_time.get("mode")),
            route_type=stop_time.get("routeType"),
        )

        lines.append(line)

    return list(set(lines)) if unique else lines


# Symbol per vehicle class (from the GTFS route type, see helper.vehicle_class)
_CLASS_SYMBOL: dict[str, str] = {
    "high_speed": "🚄",
    "long_distance": "🚄",
    "night": "🚆",
    "regional": "🚆",
    "suburban": "🚆",
    "subway": "🚇",
    "tram": "🚊",
    "bus": "🚌",
    "coach": "🚌",
    "on_demand": "🚐",
    "ride_sharing": "🚗",
    "ship": "⛴️",
    "aerial_lift": "🚡",
    "funicular": "🚞",
    "air": "✈️",
}

# Fallback per transport mode, if the API reports no known route type
_MODE_SYMBOL: dict[TransportMode, str] = {
    TransportMode.HIGHSPEED_RAIL: "🚄",
    TransportMode.LONG_DISTANCE: "🚄",
    TransportMode.RAIL: "🚆",
    TransportMode.NIGHT_RAIL: "🚆",
    TransportMode.REGIONAL_FAST_RAIL: "🚆",
    TransportMode.REGIONAL_RAIL: "🚆",
    TransportMode.SUBURBAN: "🚆",
    TransportMode.SUBWAY: "🚇",
    # MOTIS API < v5 name of SUBURBAN
    TransportMode.METRO: "🚆",
    TransportMode.TRAM: "🚊",
    TransportMode.BUS: "🚌",
    TransportMode.COACH: "🚌",
    TransportMode.FLEX: "🚐",
    TransportMode.ODM: "🚐",
    TransportMode.RIDE_SHARING: "🚗",
    TransportMode.FERRY: "⛴️",
    TransportMode.CABLE_CAR: "🚡",
    TransportMode.AERIAL_LIFT: "🚡",
    TransportMode.AREAL_LIFT: "🚡",
    TransportMode.FUNICULAR: "🚞",
    TransportMode.AIRPLANE: "✈️",
}


def _line_label(line: Line) -> str:
    """Return the label of a line in the line selector, with a vehicle symbol.

    The symbol tells e.g. a train from its replacement bus of the same name,
    if the replacement bus is a route of its own. It shows the kind of vehicle
    of the route: taken from the route type, the mode is only used if the route
    type is unknown. Single trips of a route run with another vehicle (GTFS
    trip_route_type) get no symbol of their own. The selector sorts by label,
    so the lines are grouped by vehicle.
    """
    symbol = _CLASS_SYMBOL.get(vehicle_class(line.route_type) or "") or (
        _MODE_SYMBOL.get(line.mode, "")
    )
    label = f"{line.route_short_name} - {line.head_sign}"

    return f"{symbol} {label}" if symbol else label


def _line_value(line: Line) -> str:
    """Return the option value of a line in the line selector."""
    return f"{line.route_id}---{line.direction_id}"


def _preselect_lines(
    selected: list[Line], available: list[Line]
) -> tuple[list[str], dict[str, Line]]:
    """Find the selector values of the configured lines.

    Returns the values to preselect and the configured line per value. Saving
    keeps the configured line, so the sensor keeps its unique ID and its name,
    even if the API reports another route ID or destination now. A line found by
    its exact or prefixless route ID always wins over a changed one (see
    helper.changed_route_id_matches), a changed route ID is only used for a value
    no other configured line has, and the preselected values contain no
    duplicates.
    """
    available_values = {_line_value(line) for line in available}
    found: dict[int, str] = {}
    keep: dict[str, Line] = {}

    for index, old_line in enumerate(selected):
        value = _line_value(old_line)
        if value in available_values:
            found[index] = value
            keep[value] = old_line
            continue

        # Suffix match for the old route ID format (e.g. missing de-DELFI_ prefix)
        prefixless = next(
            (
                _line_value(line)
                for line in available
                if is_same_route_id(line.route_id, old_line.route_id)
                and line.direction_id == old_line.direction_id
            ),
            None,
        )
        if prefixless:
            found[index] = prefixless
            keep.setdefault(prefixless, old_line)

    for index, old_line in enumerate(selected):
        if index in found:
            continue

        changed = next(
            (
                _line_value(line)
                for line in available
                if line.direction_id == old_line.direction_id
                and _line_value(line) not in found.values()
                and changed_route_id_matches(
                    line.route_id,
                    (old_line.route_id, old_line.api_route_id),
                    line.route_type,
                    line.route_short_name,
                    old_line.route_short_name,
                )
            ),
            None,
        )
        if changed:
            found[index] = changed
            keep[changed] = old_line

    defaults = list(dict.fromkeys(found[i] for i in sorted(found)))
    return defaults, keep


def _lines_without_departures(
    selected: list[Line], defaults: list[str], keep: dict[str, Line]
) -> list[Line]:
    """Return the configured lines that _preselect_lines did not find.

    The API only knows the lines among the next departures, so e.g. a school
    bus is missing during the holidays.
    """
    return [
        line
        for line in dict.fromkeys(selected)
        if line not in keep.values()
        # a stored route ID may lack the feed prefix
        and not any(is_same_route_id(x, _line_value(line)) for x in defaults)
    ]


async def _no_departures_text(hass: HomeAssistant) -> str:
    """Return the translated hint for lines without departures."""
    translations = await async_get_translations(
        hass, hass.config.language, "selector", {DOMAIN}
    )

    return translations.get(
        f"component.{DOMAIN}.selector.line_status.options.no_departures",
        "currently no departures",
    )


@callback
def _remove_sensors(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, lines: list[Line]
) -> None:
    """Remove the sensors of lines the user deselected."""
    registry = er.async_get(hass)

    for line in lines:
        key = line_unique_id(entry.entry_id, line.route_id, line.direction_id)

        for suffix in ("", "-expected", "-delay"):
            if entity_id := registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{key}{suffix}"
            ):
                registry.async_remove(entity_id)


async def _fetch_lines(
    stop_ids: list[str | Stop],
    unique: bool = True,
    label: str = "",
    session: ClientSession | None = None,
) -> list[Line]:
    """Fetch the lines that depart from the given stops.

    The API also reports departures of other stops it considers equivalent. They
    are left out like in the coordinator, their sensors would stay empty. For the
    same reason most stops need no request of their own: a stop is skipped if its
    departures were already part of a response.

    :param label: Name of the hub/stop, only used to make log messages readable
    :raises ValueError: If there are no lines because of a failed request. The
        message is the key of the translated error.
    """

    lines: list[Line] = []
    error: str | None = None
    covered: set[str] = set()

    api = MotisApi(REQUEST_API_URL, session)

    configured_ids = unique_stop_ids(stop_ids)
    variants = feed_year_variants(configured_ids, dt_util.now().year)

    for index, stop_id in enumerate([*configured_ids, *variants]):
        if index >= len(configured_ids) and lines:
            # The IDs of another feed year are only needed if the feed of the
            # configured ones is gone
            break

        if stop_id_matches(stop_id, list(covered)) or any(
            stop_id_matches(x, [stop_id]) for x in covered
        ):
            continue

        _LOGGER.debug("Fetching stop times for stop: %s", stop_id)

        try:
            stop_times = await _send_api_request(
                api,
                ApiCommand.STOP_TIMES,
                {
                    "stopId": stop_id,
                    "n": str(1000),
                },
            )

            covered.add(stop_id)
            covered.update(
                stop_time.get("place", {}).get("stopId", stop_id)
                for stop_time in stop_times.get("stopTimes", [])
            )
            own_stop_times = [
                stop_time
                for stop_time in stop_times.get("stopTimes", [])
                if stop_id_matches(
                    stop_time.get("place", {}).get("stopId", ""), configured_ids
                )
            ]

            lines.extend(
                _extract_lines_from_stop_times(
                    {"stopTimes": own_stop_times}, unique=unique
                )
            )
        except StopNotFoundError:
            _LOGGER.warning(
                "%s: the API does not know stop ID %s (HTTP 404), it is skipped",
                label or "Stop",
                stop_id,
            )
        except ValueError as err:
            error = (
                CONF_ERROR_CONNECTION_FAILED
                if str(err) == CONF_ERROR_CONNECTION_FAILED
                else CONF_ERROR_INVALID_RESPONSE
            )
            _LOGGER.error(
                "Error fetching stop times for stop %s: %s, continuing with next stop if available",
                stop_id,
                err,
            )

    if error and not lines:
        raise ValueError(error)

    return list(set(lines)) if unique else lines


class DeparturesFlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for ha_departures."""

    VERSION = 2
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._url: str = ""
        self._all_stops: list[Stop] = []
        self._stop = None
        self._selected_stops: list[Stop] = []
        self._lines: list[Line] = []
        self._data: dict[str, Any] = {}
        self._options: dict[str, Any] = {}

        _LOGGER.debug(" Start CONFIGURATION flow ".center(60, "="))
        _LOGGER.debug(">> ha-departures version: %s", VERSION)
        _LOGGER.debug(
            ">> config flow version %s.%s",
            DeparturesFlowHandler.VERSION,
            DeparturesFlowHandler.MINOR_VERSION,
        )

    async def async_step_user(self, user_input=None):
        """Handle a flow initialized by the user."""
        _errors: dict[str, str] = {}

        _LOGGER.debug(' Start "step_user" '.center(60, "-"))
        _LOGGER.debug(">> user input: %s", user_input)

        if user_input is not None:
            location = user_input[CONF_LOCATION]
            latitude = location["latitude"]
            longitude = location["longitude"]
            radius = location.get("radius", 1000)

            box = bounding_box(latitude, longitude, radius)

            try:
                data = await _send_api_request(
                    MotisApi(REQUEST_API_URL, async_get_clientsession(self.hass)),
                    ApiCommand.STOPS,
                    {
                        "max": f"{box[0][0]},{box[0][1]}",
                        "min": f"{box[1][0]},{box[1][1]}",
                    },
                )
            except ValueError as err:
                _errors[CONF_LOCATION] = str(err)

            if not _errors:
                self._all_stops = [Stop.from_dict(item) for item in data]
                _LOGGER.debug("%s stop(s) found", len(self._all_stops))

                self._all_stops = list(
                    filter(lambda x: x.name != "unknown", self._all_stops)
                )

                for stop in self._all_stops:
                    _LOGGER.info(
                        "> %s(%s)",
                        stop.name,
                        stop.id,
                    )

                if not self._all_stops:
                    _errors[CONF_LOCATION] = CONF_ERROR_NO_STOP_FOUND
                else:
                    return await self.async_step_stop()

        home_location = {
            CONF_LATITUDE: self.hass.config.latitude,
            CONF_LONGITUDE: self.hass.config.longitude,
        }

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_LOCATION, default=home_location
                    ): LocationSelector(
                        config={
                            "radius": True,
                        }
                    ),
                },
            ),
            errors=_errors,
        )

    async def async_step_stop(self, user_input=None):
        """Handle step to choose a stop from the available list."""
        _errors: dict[str, str] = {}

        _LOGGER.debug(' Start "step_stop" '.center(60, "-"))
        _LOGGER.debug(">> user input: %s", user_input)

        if user_input is not None:
            self._selected_stops = list(
                filter(lambda x: x.name == user_input[CONF_STOP_NAME], self._all_stops)
            )

            _LOGGER.debug(" Selected stop(s) ".center(80, "-"))
            for stop in self._selected_stops:
                _LOGGER.debug(">> %s (%s)", stop.name, stop.id)

            self._data.update(
                {
                    CONF_STOP_IDS: [x.id for x in self._selected_stops],
                    CONF_STOP_NAME: user_input[CONF_STOP_NAME],
                    CONF_STOP_COORD: [
                        self._selected_stops[0].latitude,
                        self._selected_stops[0].longitude,
                    ],
                }
            )

            try:
                self._lines = await _fetch_lines(
                    self._selected_stops,
                    unique=True,
                    label=f"Stop '{user_input[CONF_STOP_NAME]}'",
                    session=async_get_clientsession(self.hass),
                )
            except ValueError as err:
                _errors[CONF_STOP_NAME] = str(err)
            else:
                if self._lines:
                    return await self.async_step_lines()

                _errors[CONF_STOP_NAME] = CONF_ERROR_NO_LINES_FOUND

        stops = list({x.name for x in self._all_stops})

        return self.async_show_form(
            step_id="stop",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_STOP_NAME,
                        default=(user_input or {}).get(CONF_STOP_NAME, vol.UNDEFINED),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=stops,
                            multiple=False,
                            sort=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        ),
                    )
                }
            ),
            errors=_errors,
        )

    async def async_step_lines(self, user_input=None):
        """Handle step to choose needed lines."""
        _errors: dict[str, str] = {}

        _LOGGER.debug(' Start "step_lines" '.center(60, "-"))
        _LOGGER.debug(">> user input: %s", user_input)

        if user_input is not None:
            selected_lines: list[Line] = []

            for line in user_input.get(CONF_LINES, []):
                (routeId, directionId) = line.split("---")

                selected_lines.append(
                    next(
                        filter(
                            lambda x: (
                                x.route_id == routeId and x.direction_id == directionId
                            ),
                            self._lines,
                        )
                    )
                )

            if not selected_lines:
                _errors[CONF_LINES] = CONF_ERROR_NO_LINE_SELECTED
            else:
                self._options.update(
                    {
                        CONF_LINES: [x.to_dict() for x in selected_lines],
                    }
                )

                return await self.async_step_hubname()

        line_list: list[SelectOptionDict] = [
            SelectOptionDict(
                label=_line_label(line),
                value=f"{line.route_id}---{line.direction_id}",
            )
            for line in self._lines
        ]

        return self.async_show_form(
            step_id="lines",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_LINES): SelectSelector(
                        SelectSelectorConfig(
                            options=line_list,
                            multiple=True,
                            sort=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        ),
                    )
                }
            ),
            errors=_errors,
        )

    async def async_step_hubname(self, user_input=None):
        """Handle step to define a hub name."""

        _LOGGER.debug(' Start "step_hubname" '.center(60, "-"))
        _LOGGER.debug(">> user input: %s", user_input)

        stop_name = self._data.get(CONF_STOP_NAME, "")

        if user_input is not None:
            await self.async_set_unique_id(user_input.get(CONF_HUB_NAME, stop_name))
            self._abort_if_unique_id_configured()

            self._data.update({CONF_HUB_NAME: user_input[CONF_HUB_NAME]})

            return self.async_create_entry(
                title=user_input[CONF_HUB_NAME],
                data=self._data,
                options=self._options,
            )

        return self.async_show_form(
            step_id="hubname",
            data_schema=vol.Schema(
                {vol.Required(CONF_HUB_NAME, default=stop_name): cv.string}
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Return options flow."""
        return DeparturesOptionsFlowHandler(config_entry)


class DeparturesOptionsFlowHandler(config_entries.OptionsFlow):
    """Config flow options handler for ha-departures."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize options flow."""

        _LOGGER.debug(" Start OPTIONS flow ".center(60, "="))
        _LOGGER.debug(">> ha-departures version: %s", VERSION)
        _LOGGER.debug(
            ">> config flow version %s.%s",
            DeparturesFlowHandler.VERSION,
            DeparturesFlowHandler.MINOR_VERSION,
        )
        _LOGGER.debug(
            ">> config entry: %s(uid=%s)", config_entry.title, config_entry.unique_id
        )

        self._lines_selected: list[Line] = [
            Line.from_dict(x) for x in config_entry.options.get(CONF_LINES, [])
        ]
        self._lines_available: list[Line] = []
        self._lines_kept: dict[str, Line] = {}
        self._line_options: list[SelectOptionDict] = []
        self._line_defaults: list[str] = []

        _LOGGER.debug("Start configuration")

    async def async_step_init(self, user_input=None):
        """Handle the selection of the lines."""
        _errors: dict[str, str] = {}

        _LOGGER.debug(' Start "step_init" '.center(60, "-"))
        _LOGGER.debug(">> user input: %s", user_input)

        if user_input is None:
            _errors = await self._load_lines()
        elif not (lines_user_choose := user_input.get(CONF_LINES, [])):
            # A hub without lines would only cause useless requests
            _errors[CONF_LINES] = CONF_ERROR_NO_LINE_SELECTED
        else:
            lines_new_state: list[Line] = []

            for user_option in lines_user_choose:
                if user_option in self._lines_kept:
                    lines_new_state.append(self._lines_kept[user_option])
                    continue

                (route_id, direction_id) = user_option.split("---")

                lines_new_state.append(
                    next(
                        filter(
                            lambda x: (
                                x.route_id == route_id
                                and x.direction_id == direction_id
                            ),
                            self._lines_available,
                        )
                    )
                )

            # The order does not matter: lines without departures come last
            if len(lines_new_state) == len(self._lines_selected) and set(
                lines_new_state
            ) == set(self._lines_selected):
                _LOGGER.debug("No changes on entry configuration detected")
                return self.async_abort(reason=CONF_ERROR_NO_CHANGES_OPTIONS)

            # Only lines the user saw and deselected, see _load_lines
            _remove_sensors(
                self.hass,
                self.config_entry,
                [
                    line
                    for value, line in self._lines_kept.items()
                    if value not in lines_user_choose and line not in lines_new_state
                ],
            )

            return self.async_create_entry(
                title="",
                data={
                    CONF_LINES: [x.to_dict() for x in lines_new_state],
                },
            )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_LINES,
                        default=self._line_defaults,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=self._line_options,
                            multiple=True,
                            sort=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        ),
                    )
                }
            ),
            errors=_errors,
        )

    async def _load_lines(self) -> dict[str, str]:
        """Load the lines of the stop, return the errors to show in the form.

        The configured lines are always offered and preselected. Otherwise saving
        would remove the ones the API does not report at the moment.
        """
        errors: dict[str, str] = {}

        try:
            self._lines_available = await _fetch_lines(
                self.config_entry.data.get(CONF_STOP_IDS, []),
                unique=True,
                label=(
                    f"Hub '{self.config_entry.title}' (stop "
                    f"'{self.config_entry.data.get(CONF_STOP_NAME, '?')}')"
                ),
                session=async_get_clientsession(self.hass),
            )
        except ValueError as err:
            self._lines_available = []
            errors["base"] = str(err)

        self._line_defaults, self._lines_kept = _preselect_lines(
            self._lines_selected, self._lines_available
        )
        self._line_options = []

        for line in self._lines_available:
            value = _line_value(line)

            # Show a configured line with the destination its sensors have
            if value in self._lines_kept:
                line = replace(line, head_sign=self._lines_kept[value].head_sign)

            self._line_options.append(
                SelectOptionDict(label=_line_label(line), value=value)
            )

        if missing := _lines_without_departures(
            self._lines_selected, self._line_defaults, self._lines_kept
        ):
            # After a failed request nothing is known about the departures
            hint = "" if errors else f" ({await _no_departures_text(self.hass)})"

            for line in missing:
                value = _line_value(line)
                self._lines_kept[value] = line
                self._line_defaults.append(value)
                self._line_options.append(
                    SelectOptionDict(label=f"{_line_label(line)}{hint}", value=value)
                )

        return errors
