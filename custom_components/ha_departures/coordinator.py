"""DataUpdateCoordinator for ha_departures integration."""

import logging
from datetime import datetime, timedelta

from aiohttp import ClientError, ClientResponseError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api.data_classes import ApiCommand, Departure
from .api.motis_api import MotisApi, retry_after_seconds
from .const import (
    CONF_API_ROUTE_ID,
    CONF_LINES,
    CONF_STOP_COORD,
    CONF_STOP_IDS,
    DOMAIN,
    FAILED_SEARCH_RETRY_INTERVAL,
    ISSUE_LINE_RENAMED,
    MAX_RETRY_AFTER,
    MISSING_LINES_RETRY_INTERVAL,
    RADIUS_FOR_STOPS_REQUEST,
    RATE_LIMIT_PAUSE,
    REQUEST_API_URL,
    REQUEST_EXTRA_PAGE_SIZE,
    REQUEST_MAX_STOP_TIMES,
    REQUEST_RETRIES,
    REQUEST_TIMEOUT,
    REQUEST_TIMES_PER_LINE_COUNT,
    REQUEST_WINDOW_MARGIN,
    STALE_DATA_TIMEOUT,
    UPDATE_INTERVAL,
)
from .helper import (
    changed_route_id_matches,
    feed_year_variants,
    is_same_vehicle,
    route_id_matches,
    stop_id_matches,
    unique_stop_ids,
)

_LOGGER: logging.Logger = logging.getLogger(__name__)


def renamed_issue_id(entry_id: str, line: dict) -> str:
    """Return the ID of the repair issue for a (possibly) renamed line."""
    return (
        f"{ISSUE_LINE_RENAMED}_{entry_id}_"
        f"{line.get('route_id')}_{line.get('direction_id')}"
    )


def _pause_seconds(error: Exception) -> float | None:
    """Return how long to pause the requests after an error, None if not at all."""
    if not isinstance(error, ClientResponseError):
        return None

    pause = retry_after_seconds(error)

    if pause is None:
        return RATE_LIMIT_PAUSE if error.status == 429 else None

    return min(max(pause, UPDATE_INTERVAL), MAX_RETRY_AFTER)


class DeparturesDataUpdateCoordinator(TimestampDataUpdateCoordinator[list[Departure]]):
    """Class to manage fetching data from the API."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )

        _LOGGER.debug("Initializing DeparturesDataUpdateCoordinator")

        self._stop_ids: list[str] = config_entry.data.get(CONF_STOP_IDS, [])
        self._stop_coord: tuple = config_entry.data.get(CONF_STOP_COORD, ())
        self._hub_name: str = config_entry.title
        self._lines: list[dict] = list(config_entry.options.get(CONF_LINES, []))
        self._lines_count: int = len(self._lines)
        self._query_stop_id: str | None = None

        # Stop times needed so that every line that shows up is covered. The
        # window is shared by all lines of the stop, so rarely running lines
        # can lie behind the departures of busy ones.
        self._window_n: int = 0
        self._deep_search_after: datetime | None = None
        self._missing_logged: set[tuple[str, str]] = set()
        self._unknown_stops_logged: set[str] = set()

        # Routes a missing line may have been renamed to, per repair issue ID:
        # {issue ID: {route ID: destination}}
        self.renamed_candidates: dict[str, dict[str, str]] = {}

        self._client = MotisApi(REQUEST_API_URL, async_get_clientsession(hass))

    @property
    def stop_coord(self) -> tuple:
        """Return config entry stop coordinates."""
        return self._stop_coord

    @property
    def stop_ids(self) -> list[str]:
        """Return config entry stop IDs."""
        return self._stop_ids

    @property
    def hub_name(self) -> str:
        """Return config entry hub name."""
        return self._hub_name

    @property
    def data_age(self) -> timedelta | None:
        """Return the time elapsed since the last successful update."""
        if self.last_update_success_time is None:
            return None

        return dt_util.utcnow() - self.last_update_success_time

    @property
    def has_valid_data(self) -> bool:
        """Return True if the cached data is recent enough to be used."""
        age = self.data_age

        return age is not None and age < timedelta(seconds=STALE_DATA_TIMEOUT)

    @property
    def lines(self) -> int:
        """Return count of lines belong to this config entry."""
        return self._lines_count

    @lines.setter
    def lines(self, new_count: int):
        """Set count of lines belong to this config enttry."""
        self._lines_count = new_count

    async def _async_update_data(self) -> list[Departure]:
        """Perform data fetching."""

        _LOGGER.debug("Updating departure data")

        try:
            return await self._fetch_data()
        except (ClientError, TimeoutError) as e:
            _LOGGER.debug("Error fetching data from API. Error: %s", e)
            raise UpdateFailed(
                f"API request failed: {e}", retry_after=_pause_seconds(e)
            ) from e
        except (KeyError, ValueError, TypeError, AttributeError) as e:
            _LOGGER.debug("Unexpected API response. Error: %s", e)
            raise UpdateFailed(f"Unexpected API response: {e}") from e

    async def _fetch_data(self) -> list[Departure]:
        """Fetch data from endpoint."""
        COMMAND = ApiCommand.STOP_TIMES

        # Take only one stop_id and use "radius" parameter
        # to decrease amount of requests to the server. If the API does not
        # know a stop ID (anymore), the next one is tried.
        stop_ids = unique_stop_ids(self._stop_ids)
        stop_ids += feed_year_variants(stop_ids, dt_util.now().year)

        if self._query_stop_id in stop_ids:
            stop_ids.remove(self._query_stop_id)
            stop_ids.insert(0, self._query_stop_id)

        times: dict = {}

        for index, stop_id in enumerate(stop_ids):
            PARAMS = {
                "stopId": stop_id,
                "n": str(
                    min(
                        max(REQUEST_TIMES_PER_LINE_COUNT * self.lines, self._window_n),
                        REQUEST_MAX_STOP_TIMES,
                    )
                ),
                "radius": str(RADIUS_FOR_STOPS_REQUEST),
            }

            _LOGGER.debug(
                "Fetching stop times for stop_id: %s with params: %s", stop_id, PARAMS
            )

            try:
                times = await self._client.get(
                    COMMAND,
                    params=PARAMS,
                    retry=REQUEST_RETRIES,
                    timeout=REQUEST_TIMEOUT,
                )
            except ClientResponseError as e:
                if e.status != 404 or index == len(stop_ids) - 1:
                    raise

                # Once per stop ID: if no stop ID works, this comes with every update
                _LOGGER.log(
                    logging.DEBUG
                    if stop_id in self._unknown_stops_logged
                    else logging.WARNING,
                    "Hub '%s': the API does not know stop ID %s (HTTP 404), "
                    "trying the next one",
                    self._hub_name,
                    stop_id,
                )
                self._unknown_stops_logged.add(stop_id)
                continue

            self._query_stop_id = stop_id
            self._unknown_stops_logged.discard(stop_id)

            _LOGGER.debug(
                "Received %s stop times for stop_id: %s",
                len(times.get("stopTimes", [])),
                stop_id,
            )
            break

        if stop_ids:
            times = await self._load_missing_lines(COMMAND, PARAMS, times)

        return await self.hass.async_add_executor_job(self._process_data, times)

    def _first_positions(
        self, stop_times: list[dict]
    ) -> tuple[dict[int, int], dict[int, int]]:
        """Map each configured line to its first stop time position.

        Returns the positions of the exact route ID and, separately, of a
        changed route ID (see helper.changed_route_id_matches). The latter is
        only used for lines without any exact match.
        """
        exact: dict[int, int] = {}
        changed: dict[int, int] = {}

        for position, stop_time in enumerate(stop_times):
            if len(exact) == len(self._lines):
                break

            if not stop_id_matches(
                stop_time.get("place", {}).get("stopId", ""), self.stop_ids
            ):
                continue

            route_id = stop_time.get("routeId", "")

            for index, line in enumerate(self._lines):
                if index in exact or stop_time.get("directionId") != line.get(
                    "direction_id", "unknown"
                ):
                    continue

                if route_id_matches(route_id, line.get("route_id", "unknown")):
                    exact[index] = position
                elif index not in changed and changed_route_id_matches(
                    route_id,
                    (line.get("route_id", "unknown"), line.get(CONF_API_ROUTE_ID)),
                    stop_time.get("routeType"),
                    stop_time.get("routeShortName"),
                    line.get("route_short_name"),
                ):
                    changed[index] = position

        return exact, changed

    async def _load_missing_lines(
        self, command: ApiCommand, params: dict[str, str], first_page: dict
    ) -> dict:
        """Load further pages until every configured line has a departure.

        The API returns the next N stop times of the whole stop, so a rarely
        running line can lie behind the departures of busy lines (e.g. a
        regional train behind the city buses of a station). Loading stops at
        REQUEST_MAX_STOP_TIMES. Lines that are still missing afterwards (not
        running, or route ID changed) pause the search for a while, so they do
        not cost additional requests with every update. A failed request pauses
        it as well and is not retried: the first page has to be shown soon.
        """
        stop_times: list[dict] = list(first_page.get("stopTimes", []))
        cursor = first_page.get("nextPageCursor")
        first, changed = self._first_positions(stop_times)
        searched = False
        # Without a cursor the first page already holds everything there is
        complete = not cursor

        if (
            len(first) < len(self._lines)
            and cursor
            and (
                self._deep_search_after is None
                or dt_util.utcnow() >= self._deep_search_after
            )
        ):
            try:
                while (
                    len(first) < len(self._lines)
                    and cursor
                    and len(stop_times) < REQUEST_MAX_STOP_TIMES
                ):
                    page = await self._client.get(
                        command,
                        params={
                            **params,
                            "n": str(
                                min(
                                    REQUEST_EXTRA_PAGE_SIZE,
                                    REQUEST_MAX_STOP_TIMES - len(stop_times),
                                )
                            ),
                            "pageCursor": cursor,
                        },
                        timeout=REQUEST_TIMEOUT,
                    )
                    stop_times.extend(page.get("stopTimes", []))
                    cursor = page.get("nextPageCursor")
                    first, changed = self._first_positions(stop_times)

                searched = True
            except (ClientError, TimeoutError, ValueError, AttributeError) as e:
                # The first page is complete data; failing here must not drop it
                _LOGGER.debug("Error loading further stop times: %s", e)
                self._deep_search_after = dt_util.utcnow() + timedelta(
                    seconds=max(FAILED_SEARCH_RETRY_INTERVAL, _pause_seconds(e) or 0)
                )
                return {**first_page, "stopTimes": stop_times}

        if searched:
            complete = True
            # A line found only with a changed route ID keeps being searched
            # for its exact one, but not with every update
            self._deep_search_after = (
                dt_util.utcnow() + timedelta(seconds=MISSING_LINES_RETRY_INTERVAL)
                if len(first) < len(self._lines)
                else None
            )

        # Lines without their exact route ID use a changed one, if found
        first = {**changed, **first}

        self._window_n = (
            min(max(first.values()) + 1 + REQUEST_WINDOW_MARGIN, REQUEST_MAX_STOP_TIMES)
            if first
            else 0
        )
        self._log_missing_lines(first, len(stop_times))
        self._update_renamed_issues(first, stop_times, complete=complete)

        return {**first_page, "stopTimes": stop_times}

    def _log_missing_lines(self, first: dict[int, int], count: int) -> None:
        """Log once per line while it is not part of the loaded stop times."""
        for index, line in enumerate(self._lines):
            key = (line.get("route_id", "unknown"), line.get("direction_id", "unknown"))

            if index in first:
                self._missing_logged.discard(key)
            elif key not in self._missing_logged:
                self._missing_logged.add(key)
                # Info, not warning: lines that run only now and then (e.g.
                # replacement buses) are missing for days, which is normal
                _LOGGER.info(
                    "Hub '%s': line %s to '%s' (route ID %s, direction %s) is not "
                    "among the next %d departures of the API. A rarely running "
                    "line can be missing for a while; if it never shows up, its "
                    "route ID may have changed. Select the line again in the "
                    "hub options.",
                    self._hub_name,
                    line.get("route_short_name", "?"),
                    line.get("head_sign", "?"),
                    key[0],
                    key[1],
                    count,
                )

    def _find_renamed_candidates(
        self, line: dict, stop_times: list[dict]
    ) -> dict[str, str]:
        """Return the routes a missing line may have been renamed to.

        These are routes of the same name, direction and kind of vehicle at
        the configured stops that belong to no other configured line. Different
        lines can share all of this (measured in Regensburg: two bus lines
        "5"), so a candidate is never used without the user's confirmation.
        """
        name = line.get("route_short_name")
        direction = line.get("direction_id")
        candidates: dict[str, str] = {}

        if not name:
            return candidates

        for stop_time in stop_times:
            route_id = stop_time.get("routeId")

            if (
                not route_id
                or route_id in candidates
                or stop_time.get("routeShortName") != name
                or stop_time.get("directionId") != direction
                or not is_same_vehicle(
                    line.get("route_id", ""),
                    line.get("transport_mode"),
                    stop_time.get("routeType"),
                    stop_time.get("mode"),
                )
                or not stop_id_matches(
                    stop_time.get("place", {}).get("stopId", ""), self.stop_ids
                )
            ):
                continue

            if any(
                other.get("direction_id") == direction
                and changed_route_id_matches(
                    route_id,
                    (other.get("route_id", "unknown"), other.get(CONF_API_ROUTE_ID)),
                    stop_time.get("routeType"),
                    name,
                    other.get("route_short_name"),
                )
                for other in self._lines
            ):
                continue

            candidates[route_id] = stop_time.get("headsign") or "?"

        return candidates

    def _update_renamed_issues(
        self, first: dict[int, int], stop_times: list[dict], *, complete: bool
    ) -> None:
        """Create or remove the repair issues for lines that may be renamed.

        An issue is only created after a complete search, and only removed when
        the line is found again: removing it whenever the candidates are out of
        sight would also forget that the user chose to ignore it.
        """
        for index, line in enumerate(self._lines):
            issue_id = renamed_issue_id(self.config_entry.entry_id, line)

            if index in first:
                self.renamed_candidates.pop(issue_id, None)
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                continue

            if not complete:
                continue

            candidates = self._find_renamed_candidates(line, stop_times)

            if not candidates:
                continue

            self.renamed_candidates[issue_id] = candidates
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                data={
                    "entry_id": self.config_entry.entry_id,
                    "route_id": line.get("route_id"),
                    "direction_id": line.get("direction_id"),
                },
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_LINE_RENAMED,
                translation_placeholders={
                    "hub": self._hub_name,
                    "line": line.get("route_short_name", "?"),
                    "destination": line.get("head_sign", "?"),
                },
            )

    def _process_data(self, api_response: dict) -> list[Departure]:
        """Process data in a separate thread to avoid blocking the event loop."""
        departures = []
        seen: set[Departure] = set()

        for stop_time in api_response.get("stopTimes", []):
            departure = Departure.from_dict(stop_time)

            if departure not in seen and stop_id_matches(
                departure.stop_id, self.stop_ids
            ):
                seen.add(departure)
                departures.append(departure)

        return departures
