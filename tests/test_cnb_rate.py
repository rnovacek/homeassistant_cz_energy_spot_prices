"""Tests for parsing Czech National Bank exchange rates."""

from datetime import date, datetime, time
from decimal import Decimal
import json
from types import TracebackType
from typing import Any, Callable, Self, cast
from unittest.mock import AsyncMock

import aiohttp
import pytest
from freezegun import freeze_time

from custom_components.cz_energy_spot_prices.cnb_rate import CnbRate
from custom_components.cz_energy_spot_prices.coordinator import PRAGUE_TZ


class _Response:
    """Minimal asynchronous JSON response for the CNB client tests."""

    status = 200

    def __init__(self, payload: str) -> None:
        self._payload = payload

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        pass

    async def json(
        self, *, loads: Callable[[str], Any] = json.loads
    ) -> Any:
        return loads(self._payload)


class _Session:
    """Minimal client session returning one predefined response."""

    def __init__(self, payload: str) -> None:
        self._payload = payload

    def get(self, *args: object, **kwargs: object) -> _Response:
        return _Response(self._payload)


def _session_returning(payload: str) -> aiohttp.ClientSession:
    return cast(aiohttp.ClientSession, _Session(payload))


async def test_download_preserves_rate_decimal_precision() -> None:
    """CNB decimal literals must not make a binary float round-trip."""
    session = _session_returning(
        '{"rates": [{"currencyCode": "EUR", '
        '"rate": 24.3150000000000000000000000001}]}'
    )

    rates = await CnbRate(session=session).download_rates(date(2026, 9, 4))

    assert rates["rates"][0]["rate"] == Decimal(
        "24.3150000000000000000000000001"
    )


async def test_integer_rate_is_returned_as_decimal() -> None:
    """Integer-form JSON rates must still satisfy the Decimal API contract."""
    session = _session_returning(
        '{"rates": [{"currencyCode": "EUR", "rate": 24, "validFor": "2026-09-04"}]}'
    )

    rates = await CnbRate(session=session).get_current_rates()

    assert rates["EUR"] == Decimal("24")
    assert isinstance(rates["EUR"], Decimal)


@pytest.mark.parametrize(
    ("day", "valid_for", "afternoon_checks"),
    [
        (date(2026, 12, 12), "2026-12-11", 0),
        (date(2026, 12, 24), "2026-12-23", 3),
    ],
    ids=["weekend", "weekday-holiday"],
)
async def test_reuses_last_published_rates_without_repeated_downloads(
    mock_cnb: AsyncMock, day: date, valid_for: str, afternoon_checks: int
) -> None:
    eur_rate = Decimal("24.390")
    mock_cnb.return_value = {
        "rates": [{"currencyCode": "EUR", "validFor": valid_for, "rate": eur_rate}]
    }
    client = CnbRate()

    with freeze_time(datetime.combine(day, time(), PRAGUE_TZ)) as freezer:
        assert (await client.get_current_rates())["EUR"] == eur_rate
        for check_time in (
            time(14, 45),
            time(14, 50),
            time(15, 45),
            time(16, 45),
            time(20),
        ):
            freezer.move_to(datetime.combine(day, check_time, PRAGUE_TZ))
            assert (await client.get_current_rates())["EUR"] == eur_rate

    assert mock_cnb.await_count == 1 + afternoon_checks
