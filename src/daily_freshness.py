#!/usr/bin/env python3
"""Shared freshness rules for the daily Hong Kong data run."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

HK_TZ = ZoneInfo("Asia/Hong_Kong")
_FULL_WINDOW_END_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*$")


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
    """Earliest acceptable data cutoff for a snapshot date."""
    if max_lag_days < 0:
        raise ValueError("max_lag_days must be non-negative")
    snapshot_date = as_date(snapshot)
    if snapshot_date is None:
        raise ValueError("snapshot must be a valid date")
    return snapshot_date - timedelta(days=max_lag_days)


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
