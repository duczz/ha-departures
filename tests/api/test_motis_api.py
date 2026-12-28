"""Tests for the Motis API client."""

import logging

import pytest
from aiohttp import ClientError, ClientResponseError
from aioresponses import aioresponses

from custom_components.ha_departures.api.data_classes import ApiCommand
from custom_components.ha_departures.api.motis_api import (
    MotisApi,
    retry_after_seconds,
)


@pytest.fixture
def mock_api():  # noqa: D103
    return MotisApi(base_url="http://test.api")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command"),
    [
        (ApiCommand.STOPS),
        (ApiCommand.STOP_TIMES),
        (ApiCommand.ONE_TO_ALL),
        (ApiCommand.REVERSE_GEOCODE),
    ],
)
async def test_get_success(mock_api, command):  # noqa: D103
    params = {"param1": "value1"}
    mock_response = {"data": "value"}

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{command.value}?param1=value1",
            payload=mock_response,
            status=200,
        )

        result = await mock_api.get(command, params)

    assert result == mock_response


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command"),
    [
        (ApiCommand.STOPS),
        (ApiCommand.STOP_TIMES),
        (ApiCommand.ONE_TO_ALL),
        (ApiCommand.REVERSE_GEOCODE),
    ],
)
async def test_get_http_error(mock_api, command):  # noqa: D103
    params = {"param1": "value1"}

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{command.value}?param1=value1",
            status=404,
        )

        with pytest.raises(ClientResponseError):
            await mock_api.get(command, params)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command"),
    [
        (ApiCommand.STOPS),
        (ApiCommand.STOP_TIMES),
        (ApiCommand.ONE_TO_ALL),
        (ApiCommand.REVERSE_GEOCODE),
    ],
)
async def test_get_network_error(mock_api, command):  # noqa: D103
    params = {"param1": "value1"}

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{command.value}?param1=value1",
            exception=ClientError("boom"),
        )

        with pytest.raises(ClientError):
            await mock_api.get(command, params, retry=0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command"),
    [
        (ApiCommand.STOPS),
        (ApiCommand.STOP_TIMES),
        (ApiCommand.ONE_TO_ALL),
        (ApiCommand.REVERSE_GEOCODE),
    ],
)
async def test_get_max_retries_exceeded(mock_api, command):  # noqa: D103
    params = {"param1": "value1"}

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{command.value}?param1=value1",
            status=404,
        )
        mocked.get(
            f"http://test.api/{command.value}?param1=value1",
            status=404,
        )

        with pytest.raises(ClientResponseError):
            await mock_api.get(command, params, retry=1)  # Set retry to 1 for testing


@pytest.mark.asyncio
async def test_get_timeout_error(mock_api):  # noqa: D103
    params = {"param1": "value1"}

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{ApiCommand.STOP_TIMES.value}?param1=value1",
            exception=TimeoutError(),
        )

        with pytest.raises(TimeoutError):
            await mock_api.get(ApiCommand.STOP_TIMES, params, retry=0)


@pytest.mark.asyncio
async def test_get_timeout_is_retried(mock_api, monkeypatch):  # noqa: D103
    params = {"param1": "value1"}
    url = f"http://test.api/{ApiCommand.STOP_TIMES.value}?param1=value1"

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("asyncio.sleep", no_sleep)

    with aioresponses() as mocked:
        mocked.get(url, exception=TimeoutError())
        mocked.get(url, payload={"data": "value"}, status=200)

        result = await mock_api.get(ApiCommand.STOP_TIMES, params, retry=1)

    assert result == {"data": "value"}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 404, 429, 503])
async def test_failure_is_logged_by_the_caller(mock_api, caplog, status):
    """The client only logs for debugging, otherwise outages flood the log."""
    params = {"param1": "value1"}

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{ApiCommand.STOP_TIMES.value}?param1=value1",
            status=status,
        )

        with caplog.at_level(logging.DEBUG), pytest.raises(ClientResponseError):
            await mock_api.get(ApiCommand.STOP_TIMES, params)

    failed = [r for r in caplog.records if "failed after" in r.getMessage()]

    assert [r.levelno for r in failed] == [logging.DEBUG]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "headers", "requests"),
    [(503, {}, 2), (503, {"Retry-After": "60"}, 1), (429, {}, 1)],
)
async def test_no_retry_if_the_api_wants_a_pause(
    mock_api, monkeypatch, status, headers, requests
):
    """Only failures of the server are retried, not rejected requests."""
    calls = []

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("asyncio.sleep", no_sleep)

    with aioresponses() as mocked:
        mocked.get(
            f"http://test.api/{ApiCommand.STOP_TIMES.value}",
            status=status,
            headers=headers,
            repeat=True,
            callback=lambda *_args, **_kwargs: calls.append(1),
        )

        with pytest.raises(ClientResponseError):
            await mock_api.get(ApiCommand.STOP_TIMES, retry=1)

    assert len(calls) == requests


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 120),
        ("Mon, 28 Dec 2026 12:10:00 GMT", 600),
        ("Mon, 28 Dec 2026 11:00:00 GMT", 0),
        ("soon", None),
        ("", None),
    ],
)
def test_retry_after_seconds(freezer, value, expected):
    """The header contains seconds or a date."""
    freezer.move_to("2026-12-28 12:00:00+00:00")
    error = ClientResponseError(None, (), status=429, headers={"Retry-After": value})

    assert retry_after_seconds(error) == expected
    error.headers = None
    assert retry_after_seconds(error) is None
