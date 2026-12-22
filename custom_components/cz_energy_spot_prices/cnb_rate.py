from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from typing import Any, TypedDict, cast
from zoneinfo import ZoneInfo

import aiohttp

from homeassistant.util.dt import utcnow


_AFTERNOON_RECHECK_TIMES = (time(14, 45), time(15, 45), time(16, 45))


def afternoon_recheck_times(day: date) -> tuple[time, ...]:
    """Return Prague-time recheck slots for a possible publication day."""
    return _AFTERNOON_RECHECK_TIMES if day.weekday() < 5 else ()


class InvalidDateError(Exception):
    """Exception raised for invalid date format in CNB API response."""

    pass


class Rate(TypedDict):
    validFor: str
    order: int
    country: str
    currency: str
    amount: int
    currencyCode: str
    rate: Decimal | int


def _decimal_loads(data: str) -> Any:
    """Decode JSON floating-point values without a binary float round-trip."""
    return json.loads(data, parse_float=Decimal)


class Rates(TypedDict):
    rates: list[Rate]


class RateError(TypedDict):
    description: str
    errorCode: str
    happenedAt: str
    endPoint: str
    messageId: str


class CnbRateError(Exception):
    pass


class CnbRate:
    RATES_URL: str = "https://api.cnb.cz/cnbapi/exrates/daily"

    def __init__(self, session: aiohttp.ClientSession | None = None) -> None:
        self._timezone: ZoneInfo = ZoneInfo("Europe/Prague")
        self._rates: dict[str, Decimal] = {}
        self._valid_for: date | None = None
        self._last_checked_at: datetime | None = None
        self._session = session

    @asynccontextmanager
    async def _session_ctx(self) -> AsyncIterator[aiohttp.ClientSession]:
        """Yield the injected session if available, otherwise create and close
        a temporary one. Lets the rest of the code be agnostic about session
        ownership.
        """
        if self._session is not None:
            yield self._session
            return
        async with aiohttp.ClientSession() as session:
            yield session

    async def download_rates(self, day: date) -> Rates:
        params = {"date": day.isoformat()}

        text: Rates
        async with self._session_ctx() as session:
            async with session.get(self.RATES_URL, params=params) as response:
                if response.status > 299:
                    if response.status == 400:
                        error = cast(RateError, await response.json())
                        if error.get("errorCode") == "VALIDATION_ERROR":
                            raise InvalidDateError(f"Invalid date format: {day}")

                    raise CnbRateError(
                        f"Error {response.status} while downloading rates"
                    )
                text = cast(Rates, await response.json(loads=_decimal_loads))
        return text

    async def get_day_rates(self, day: date) -> tuple[date, dict[str, Decimal]]:
        """Return the publication date and rates for the requested day."""
        rates: dict[str, Decimal] = {
            "CZK": Decimal(1),
        }

        cnb_rates: Rates | None = None
        for previous_day in range(0, 7):
            try:
                cnb_rates = await self.download_rates(
                    day - timedelta(days=previous_day)
                )
                break
            except InvalidDateError:
                continue

        if not cnb_rates:
            raise CnbRateError("Could not download CNB rates for last 7 days")

        daily_rates = cnb_rates["rates"]
        if not daily_rates:
            raise CnbRateError("No rates in CNB daily response")

        try:
            valid_for = date.fromisoformat(daily_rates[0]["validFor"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CnbRateError("Missing or invalid validity date in CNB rates") from exc

        for rate in daily_rates:
            rates[rate["currencyCode"]] = Decimal(rate["rate"])

        return valid_for, rates

    async def get_current_rates(self) -> dict[str, Decimal]:
        now = utcnow().astimezone(self._timezone)
        day = now.date()
        checked_at = self._last_checked_at

        if (
            checked_at is None
            or checked_at.date() != day
            or self._valid_for is None
            or (
                self._valid_for < day
                and any(
                    checked_at.time() < recheck_time <= now.time()
                    for recheck_time in afternoon_recheck_times(day)
                )
            )
        ):
            self._valid_for, self._rates = await self.get_day_rates(day)
            self._last_checked_at = now

        return self._rates


if __name__ == '__main__':
    import asyncio
    cnb_rate = CnbRate()
    rates = asyncio.run(cnb_rate.get_current_rates())
    for iso, rate in rates.items():
        print(iso, rate)
