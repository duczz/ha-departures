"""Helper function for custom integration."""

import logging
import math
import re
from datetime import datetime
from functools import lru_cache

from homeassistant.util import dt as dt_util
from slugify import slugify

_LOGGER = logging.getLogger(__name__)


def line_unique_id(entry_id: str, route_id: str, direction_id: str) -> str:
    """Return the unique ID all sensors of a line are based on.

    It only contains what never changes for a configured line. The name of the
    hub and the destination do: the user can rename the hub, and the API reports
    the destination of the next trip.
    """
    return f"{entry_id}-{route_id}-{direction_id}"


def legacy_line_unique_id(
    hub_name: str, route_id: str, direction_id: str, head_sign: str
) -> str:
    """Return the unique ID a line had up to config entry version 2.0."""
    return f"{slugify(hub_name)}-{route_id}-{direction_id}-{slugify(head_sign)}"


def str_to_datetime(date: str) -> datetime | None:
    """Convert a time string to a (local) datetime object.

    Args:
        date (str): The date/time string in ISO 8601 format.

    Returns:
        datetime | None: The corresponding (local) datetime object, or None if the input is invalid.

    """
    if not date:
        return None

    try:
        dt = dt_util.parse_datetime(date)

        return dt_util.as_local(dt) if dt else None
    except ValueError:
        _LOGGER.error("Invalid datetime format: %s", date)
        return None


def bounding_box(lat, lon, radius_m):
    """Calculate a bounding box around a point given a radius in meters."""

    meters_per_degree = 111_320

    delta_lat = radius_m / meters_per_degree
    delta_lon = radius_m / (meters_per_degree * math.cos(math.radians(lat)))

    upper_left = (lat + delta_lat, lon - delta_lon)
    lower_right = (lat - delta_lat, lon + delta_lon)

    return upper_left, lower_right


def normalize_stop_id(stop_id: str) -> str:
    """Remove all trailing "_G" suffixes from a stop ID.

    Transitous returns the same stop with a varying number of "_G" suffixes
    (e.g. "...:293", "...:293_G", "...:293_G_G").
    """
    return re.sub(r"(?:_G)+$", "", stop_id)


# Year at the end of a feed tag, e.g. "at-PTA-Eastern-Region-Flex-2027_..."
_FEED_YEAR = re.compile(r"^([^_]*-)20\d{2}(?=_)")


def without_feed_year(api_id: str) -> str:
    """Return a stop or route ID without the year of its feed.

    Some feeds are published anew every year under a tag with the year. The
    IDs behind the tag stay the same: "...-Flex-2026_at:49:1744:0:1" became
    "...-Flex-2027_at:49:1744:0:1" (measured).
    """
    return _FEED_YEAR.sub(r"\1", api_id)


def feed_year_variants(stop_ids: list[str], year: int) -> list[str]:
    """Return the stop IDs as the feeds of this and the next year name them.

    Only stop IDs of feeds with a year have variants. The next year is needed
    because the feed is replaced before the year ends.
    """
    return [
        variant
        for new_year in (year, year + 1)
        for stop_id in stop_ids
        if (variant := _FEED_YEAR.sub(rf"\g<1>{new_year}", stop_id)) != stop_id
        and variant not in stop_ids
    ]


def unique_stop_ids(stop_ids: list) -> list[str]:
    """Return the normalized stop IDs without duplicates, keeping the order.

    The stop list of Transitous contains the same stop several times
    ("...:293", "...:293_G", "...:293_G_G"); all of them are requested alike.
    """
    return list(dict.fromkeys(normalize_stop_id(str(s)) for s in stop_ids))


@lru_cache(maxsize=4096)
def _comparable_stop_id(stop_id: str) -> str:
    """Return a stop ID as it is compared.

    Cached: every update compares up to 1000 departures with all IDs of the stop.
    """
    return without_feed_year(normalize_stop_id(stop_id))


def stop_id_matches(stop_id: str, configured_ids: list[str]) -> bool:
    """Check whether a stop ID from the API belongs to one of the configured stops.

    A stop matches if its normalized ID equals a configured (normalized) ID or is
    a child of it, e.g. platform "...:9991:1:1" for the configured stop "...:9991".
    The child check respects the ":" boundary, so "...:91" never matches "...:911".
    The year of the feed is ignored (see ``without_feed_year``).
    """
    normalized = _comparable_stop_id(stop_id)

    return any(
        normalized == base or normalized.startswith(f"{base}:")
        for base in map(_comparable_stop_id, configured_ids)
    )


_ROUTE_TYPE_SUFFIX = re.compile(r"_(\d{1,4})$")

# Feed whose route IDs end with the route type and change it for existing lines
_ROUTE_TYPE_CHANGING_FEED = "de-DELFI_"

# Vehicle class of a GTFS route type, as the Transitous backend (MOTIS/nigiri,
# src/loader/gtfs/route.cc, to_clasz) classifies the explicitly listed types.
# Types of the same class are the same kind of vehicle, e.g. 100 and 106 are
# both regional trains, while 3 (bus) and 106 (train) or 101 (ICE) and 102 (IC)
# are not. Types nigiri maps to "other" or only by range (1000-1299, ships and
# air) are left out: vehicle_class returns None for them and no ID is healed.
_VEHICLE_CLASS: dict[int, str] = {
    0: "tram",
    1: "subway",
    2: "regional",
    3: "bus",
    4: "ship",
    5: "funicular",
    6: "aerial_lift",
    7: "funicular",
    11: "bus",
    **dict.fromkeys(
        (100, 103, 106, 107, 108, 110, 111, 112, 113, 115, 117), "regional"
    ),
    101: "high_speed",
    **dict.fromkeys((102, 104, 114), "long_distance"),
    105: "night",
    109: "suburban",
    116: "funicular",
    **dict.fromkeys((200, 201, 202, 205, 206, 207, 209), "coach"),
    **dict.fromkeys((203, 204, 208), "bus"),
    **dict.fromkeys((400, 401, 402), "subway"),
    **dict.fromkeys((403, 404), "suburban"),
    **dict.fromkeys((*range(700, 715), 716, 800), "bus"),
    715: "on_demand",
    **dict.fromkeys(range(900, 907), "tram"),
    **dict.fromkeys((1000, 1200), "ship"),
    1100: "air",
    **dict.fromkeys((1300, 1301, 1302, 1304, 1306, 1307), "aerial_lift"),
    1400: "funicular",
    **dict.fromkeys(range(1500, 1508), "on_demand"),
    1551: "ride_sharing",
}


# Chain of "_D" markers in front of the route type suffix
_DUPLICATE_MARKERS = re.compile(r"(?:_D)+(?=_\d{1,4}$)")


def canonical_route_id(route_id: str) -> str:
    """Return the notation-independent form of a DELFI route ID.

    The feed writes the same line in different notations over time. Measured
    changes, each with the same line name, direction and destination:

    * "...:60-607|607|StadtBus:1069_3" became "...:60-607_607_StadtBus:1069_3"
    * "...:RE2:_106" became "...:RE2:_D_D_106"
    """
    return _DUPLICATE_MARKERS.sub("", route_id.replace("|", "_"))


def vehicle_class(route_type: int | str | None) -> str | None:
    """Return the vehicle class of a GTFS route type, None if unknown."""
    try:
        return _VEHICLE_CLASS.get(int(route_type))
    except (TypeError, ValueError):
        return None


def is_same_route_id(route_id: str, configured_route_id: str) -> bool:
    """Check whether two route IDs are equal, apart from the feed prefix.

    Stored route IDs may lack the feed prefix (e.g. "de-DELFI_").
    """
    return route_id == configured_route_id or route_id.endswith(
        f"_{configured_route_id}"
    )


def route_id_matches(
    route_id: str,
    configured_route_id: str,
    route_type: int | str | None = None,
    route_short_name: str | None = None,
    configured_short_name: str | None = None,
) -> bool:
    """Check whether a route ID from the API belongs to a configured line.

    Stored route IDs may lack the feed prefix (see ``is_same_route_id``).

    DELFI route IDs end with the GTFS route type ("..._106"), and the feed
    changes it for existing lines ("..._100" in one feed version, "..._106" in
    the next). Called with the API's ``route_type`` and the short names, such
    a changed ID is accepted if all of this holds:

    * both IDs end with "_<1-4 digits>" and the API's suffix equals the
      ``route_type`` the API reports for this departure,
    * both route types are the same kind of vehicle (``vehicle_class``), so a
      train line never shows a replacement bus and an ICE line never an IC,
    * the short names are equal and not empty,
    * an identifier remains after the feed tag (feeds with plain numeric
      route IDs have no route type suffix, the number is the line itself),
    * the rest of the IDs matches at an "_" boundary, regardless of their
      notation (``canonical_route_id``).

    Only DELFI (feed tag "de-DELFI") is handled this way: there the change of
    the route type and of the notation was observed, and its suffix always is
    the route type.
    For other feeds only the year of the feed may differ, if the short names
    are equal and not empty (see ``without_feed_year``).

    Callers use the changed ID only for lines whose exact route ID is not in
    the data.
    """
    if is_same_route_id(route_id, configured_route_id):
        return True

    if not route_short_name or route_short_name != configured_short_name:
        return False

    if without_feed_year(route_id) == without_feed_year(configured_route_id):
        return True

    if not route_id.startswith(_ROUTE_TYPE_CHANGING_FEED):
        return False

    route_id = canonical_route_id(route_id)
    configured_route_id = canonical_route_id(configured_route_id)

    api_suffix = _ROUTE_TYPE_SUFFIX.search(route_id)
    stored_suffix = _ROUTE_TYPE_SUFFIX.search(configured_route_id)

    if not (api_suffix and stored_suffix) or str(route_type) != api_suffix.group(1):
        return False

    api_class = vehicle_class(route_type)

    if api_class is None or api_class != vehicle_class(stored_suffix.group(1)):
        return False

    api_base = route_id[: api_suffix.start()]
    stored_base = configured_route_id[: stored_suffix.start()]

    if "_" not in api_base or not api_base.split("_", 1)[1]:
        return False

    return api_base.endswith(stored_base) and (
        len(api_base) == len(stored_base) or api_base[-len(stored_base) - 1] == "_"
    )


def changed_route_id_matches(
    route_id: str,
    known_route_ids: tuple[str | None, ...],
    route_type: int | str | None,
    route_short_name: str | None,
    configured_short_name: str | None,
) -> bool:
    """Check whether a route ID is a changed one of a configured line.

    The known route IDs of a line are the stored one and, if any, the one the
    user confirmed in a repair. The route ID may differ from them only in ways
    known to be harmless (see ``route_id_matches``). Callers prefer the exact
    stored route ID.
    """
    return any(
        route_id_matches(
            route_id,
            known_id,
            route_type,
            route_short_name,
            configured_short_name,
        )
        for known_id in known_route_ids
        if known_id
    )


def is_same_vehicle(
    configured_route_id: str,
    configured_mode: str | None,
    route_type: int | str | None,
    mode: str | None,
) -> bool:
    """Check whether a departure runs with the kind of vehicle of a line.

    The mode of a line may differ between its trips (e.g. a regional train
    reported as long distance), so for DELFI the route type at the end of the
    stored route ID is compared as well.
    """
    if mode and mode == configured_mode:
        return True

    if not configured_route_id.startswith(_ROUTE_TYPE_CHANGING_FEED):
        return False

    suffix = _ROUTE_TYPE_SUFFIX.search(configured_route_id)
    configured_class = vehicle_class(suffix.group(1)) if suffix else None

    return configured_class is not None and configured_class == vehicle_class(
        route_type
    )
