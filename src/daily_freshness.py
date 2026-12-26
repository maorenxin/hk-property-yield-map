#!/usr/bin/env python3
"""Shared freshness rules for the daily Hong Kong data run."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

HK_TZ = ZoneInfo("Asia/Hong_Kong")
_FULL_WINDOW_END_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*$")

# Official gazetted Hong Kong general holidays (GovHK / Cap. 149), excluding Sundays
# which are handled by the weekday check.  Years outside this table fall back to
# computed solar + Easter general holidays so future years degrade gracefully.
_HK_GAZETTED_HOLIDAYS: dict[int, frozenset[date]] = {
    2025: frozenset({
        date(2025, 1, 1),   # First day of January
        date(2025, 1, 29),  # Lunar New Year's Day
        date(2025, 1, 30),  # Second day of Lunar New Year
        date(2025, 1, 31),  # Third day of Lunar New Year
        date(2025, 4, 4),   # Ching Ming Festival
        date(2025, 4, 18),  # Good Friday
        date(2025, 4, 19),  # Day following Good Friday
        date(2025, 4, 21),  # Easter Monday
        date(2025, 5, 1),   # Labour Day
        date(2025, 5, 5),   # Birthday of the Buddha
        date(2025, 5, 31),  # Tuen Ng Festival
        date(2025, 7, 1),   # HKSAR Establishment Day
        date(2025, 10, 1),  # National Day
        date(2025, 10, 7),  # Day following Mid-Autumn Festival
        date(2025, 10, 29), # Chung Yeung Festival
        date(2025, 12, 25), # Christmas Day
        date(2025, 12, 26), # First weekday after Christmas Day
    }),
    2026: frozenset({
        date(2026, 1, 1),   # First day of January
        date(2026, 2, 17),  # Lunar New Year's Day
        date(2026, 2, 18),  # Second day of Lunar New Year
        date(2026, 2, 19),  # Third day of Lunar New Year
        date(2026, 4, 3),   # Good Friday
        date(2026, 4, 4),   # Day following Good Friday
        date(2026, 4, 6),   # Day following Ching Ming Festival
        date(2026, 4, 7),   # Day following Easter Monday
        date(2026, 5, 1),   # Labour Day
        date(2026, 5, 25),  # Day following Birthday of the Buddha
        date(2026, 6, 19),  # Tuen Ng Festival
        date(2026, 7, 1),   # HKSAR Establishment Day
        date(2026, 9, 26),  # Day following Mid-Autumn Festival
        date(2026, 10, 1),  # National Day
        date(2026, 10, 19), # Day following Chung Yeung Festival
        date(2026, 12, 25), # Christmas Day
        date(2026, 12, 26), # First weekday after Christmas Day
    }),
    2027: frozenset({
        date(2027, 1, 1),   # First day of January
        date(2027, 2, 6),   # Lunar New Year's Day
        date(2027, 2, 8),   # Third day of Lunar New Year
        date(2027, 2, 9),   # Fourth day of Lunar New Year (substitute)
        date(2027, 3, 26),  # Good Friday
        date(2027, 3, 27),  # Day following Good Friday
        date(2027, 3, 29),  # Easter Monday
        date(2027, 4, 5),   # Ching Ming Festival
        date(2027, 5, 1),   # Labour Day
        date(2027, 5, 13),  # Birthday of the Buddha
        date(2027, 6, 9),   # Tuen Ng Festival
        date(2027, 7, 1),   # HKSAR Establishment Day
        date(2027, 9, 16),  # Day following Mid-Autumn Festival
        date(2027, 10, 1),  # National Day
        date(2027, 10, 8),  # Chung Yeung Festival
        date(2027, 12, 25), # Christmas Day
        date(2027, 12, 27), # First weekday after Christmas Day (substitute)
    }),
}


def _easter_sunday(year: int) -> date:
    """Compute Gregorian Easter Sunday (Meeus/Jones/Butcher algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


@lru_cache(maxsize=32)
def hk_general_holidays(year: int) -> frozenset[date]:
    """Return Hong Kong general holidays (excluding regular Sundays) for ``year``."""
    gazetted = _HK_GAZETTED_HOLIDAYS.get(year)
    if gazetted is not None:
        return gazetted

    holidays: set[date] = set()
    for month, day in ((1, 1), (5, 1), (7, 1), (10, 1)):
        observed = date(year, month, day)
        holidays.add(observed + timedelta(days=1) if observed.weekday() == 6 else observed)

    easter = _easter_sunday(year)
    holidays.update({
        easter - timedelta(days=2),  # Good Friday
        easter - timedelta(days=1),  # Day following Good Friday
        easter + timedelta(days=1),  # Easter Monday
    })

    christmas = date(year, 12, 25)
    if christmas.weekday() == 6:  # Sunday -> Mon & Tue
        holidays.update({date(year, 12, 26), date(year, 12, 27)})
    elif christmas.weekday() == 5:  # Saturday -> Sat & Mon
        holidays.update({christmas, date(year, 12, 27)})
    else:
        holidays.update({christmas, date(year, 12, 26)})
    return frozenset(holidays)


def is_hk_public_holiday(day: date) -> bool:
    """Whether ``day`` is a Hong Kong general holiday (excluding regular weekends)."""
    return day in hk_general_holidays(day.year)


def is_hk_working_day(day: date) -> bool:
    """Whether Hong Kong Land Registry / weekday market filings operate on ``day``."""
    return day.weekday() < 5 and not is_hk_public_holiday(day)


def as_date(value: Any) -> date | None:
    """Return a calendar date, using Hong Kong time for aware timestamps."""
    if value is None:
        return None
    # pandas.NaT is both a datetime/date-like sentinel and does not compare
    # with normal dates; treat it as missing rather than propagating a crash.
    try:
        if value != value:
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(HK_TZ)
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    if "T" in text or " " in text:
        try:
            return as_date(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            pass
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def parse_full_window_max(value: str | None) -> date | None:
    """Parse the final date from a map_data.js ``full_window`` range."""
    if not value:
        return None
    match = _FULL_WINDOW_END_RE.search(str(value).strip())
    if not match:
        return None
    return as_date(match.group(1))


def freshness_floor(snapshot: Any, max_lag_days: int = 1) -> date:
    """Earliest acceptable data cutoff for a snapshot date.

    Steps back ``max_lag_days`` Hong Kong working days (skipping weekends and
    Hong Kong general holidays) so non-working weekends and public holidays do
    not trigger false stale failures while still enforcing strict working-day
    freshness on every operating day.
    """
    if max_lag_days < 0:
        raise ValueError("max_lag_days must be non-negative")
    snapshot_date = as_date(snapshot)
    if snapshot_date is None:
        raise ValueError("snapshot must be a valid date")
    if max_lag_days == 0:
        return snapshot_date
    cursor = snapshot_date
    remaining = max_lag_days
    while remaining > 0:
        cursor -= timedelta(days=1)
        if is_hk_working_day(cursor):
            remaining -= 1
    return cursor


def is_fresh(cutoff: Any, snapshot: Any, max_lag_days: int = 1) -> bool:
    """Whether data ending at ``cutoff`` is recent enough for ``snapshot``."""
    cutoff_date = as_date(cutoff)
    snapshot_date = as_date(snapshot)
    if cutoff_date is None or snapshot_date is None:
        return False
    return freshness_floor(snapshot_date, max_lag_days) <= cutoff_date <= snapshot_date


def require_fresh(cutoff: Any, snapshot: Any, max_lag_days: int = 1) -> date:
    """Raise a diagnostic error when upstream data is older than allowed."""
    cutoff_date = as_date(cutoff)
    snapshot_date = as_date(snapshot)
    floor = freshness_floor(snapshot_date, max_lag_days)
    if not is_fresh(cutoff_date, snapshot_date, max_lag_days):
        raise RuntimeError(
            "upstream data is stale: "
            f"cutoff={cutoff_date.isoformat() if cutoff_date else 'missing'} "
            f"expected={floor.isoformat()}..{snapshot_date.isoformat()} "
            f"max_lag_days={max_lag_days}"
        )
    return cutoff_date


def should_refresh(
    *,
    today: Any,
    build_date: Any,
    asset_date: Any,
    data_date: Any,
    max_lag_days: int = 1,
    force: bool = False,
) -> bool:
    """Apply the daily idempotency gate, including data freshness."""
    if force:
        return True
    today_date = as_date(today)
    build_day = as_date(build_date)
    asset_day = as_date(asset_date)
    return not (
        today_date is not None
        and build_day == today_date
        and asset_day == today_date
        and is_fresh(data_date, today_date, max_lag_days)
    )


def map_fresh_cutoff(
    payload: dict[str, Any], today: Any | None = None, max_lag_days: int = 1
) -> date | None:
    """Read a conservative, fail-closed fresh cutoff from a map payload.

    Old maps without fresh metadata fall back to ``full_window``.  New maps
    must expose both sides and a consistent scalar; if ``today`` is supplied,
    both sides must independently pass the freshness check.  Invalid new
    metadata returns ``None`` so the guard reruns rather than failing open.
    """
    has_side = "fresh_date_max_by_type" in payload
    has_scalar = "fresh_date_max" in payload
    if not has_side and not has_scalar:
        return parse_full_window_max(payload.get("full_window"))

    by_type = payload.get("fresh_date_max_by_type")
    if not isinstance(by_type, dict):
        return None
    side_dates = [as_date(by_type.get("Sale")), as_date(by_type.get("Rent"))]
    if any(value is None for value in side_dates):
        return None
    if today is not None and not all(
        is_fresh(value, today, max_lag_days) for value in side_dates
    ):
        return None
    cutoff = min(side_dates)
    scalar = as_date(payload.get("fresh_date_max"))
    if scalar is None or scalar != cutoff:
        return None
    return cutoff
