from datetime import date, timedelta
import gzip
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from daily_freshness import (  # noqa: E402
    freshness_floor,
    is_fresh,
    is_hk_public_holiday,
    is_hk_working_day,
    parse_full_window_max,
    require_fresh,
)
from update_hk_daily import (  # noqa: E402
    can_slice_be_empty,
    date_slices,
    merge_frames,
    raw_slice_dir,
    validate_fresh_frames,
    validate_snapshot_window,
    validate_window_args,
)


def test_date_slices_are_inclusive_and_contiguous():
    assert date_slices(date(2026, 10, 28), 7, 3) == [
        (date(2026, 10, 22), date(2026, 10, 24)),
        (date(2026, 10, 25), date(2026, 10, 27)),
        (date(2026, 10, 28), date(2026, 10, 28)),
    ]


def test_merge_frames_refreshes_same_id_and_keeps_history():
    base = pd.DataFrame(
        [
            {"source_record_id": "a", "analysis_date": pd.Timestamp("2026-01-01"), "price_hkd": 1},
            {"source_record_id": "b", "analysis_date": pd.Timestamp("2026-01-02"), "price_hkd": 2},
        ]
    )
    fresh = pd.DataFrame(
        [
            {"source_record_id": "a", "analysis_date": pd.Timestamp("2026-01-01"), "price_hkd": 10},
            {"source_record_id": "c", "analysis_date": pd.Timestamp("2026-01-03"), "price_hkd": 3},
        ]
    )
    merged, added = merge_frames(base, fresh)
    assert added == 1
    assert merged.source_record_id.tolist() == ["a", "b", "c"]
    assert merged.loc[merged.source_record_id == "a", "price_hkd"].item() == 10


def test_full_window_end_is_parsed():
    assert parse_full_window_max("1990-01-12 ~ 2026-12-03") == date(2026, 12, 3)
    assert parse_full_window_max("malformed") is None


def test_freshness_allows_only_one_day_lag():
    assert is_fresh(date(2026, 12, 3), date(2026, 12, 4), max_lag_days=1)
    assert is_fresh(date(2026, 12, 4), date(2026, 12, 4), max_lag_days=1)
    assert not is_fresh(date(2026, 12, 3), date(2026, 12, 5), max_lag_days=1)
    assert not is_fresh(None, date(2026, 12, 5), max_lag_days=1)


def test_stale_data_is_rejected_with_diagnostic():
    with pytest.raises(RuntimeError, match="upstream data is stale"):
        require_fresh(date(2026, 12, 3), date(2026, 12, 5), max_lag_days=1)


def test_future_and_missing_cutoffs_are_not_fresh():
    assert not is_fresh(date(2026, 12, 6), date(2026, 12, 5), max_lag_days=1)
    assert not is_fresh(pd.NaT, date(2026, 12, 5), max_lag_days=1)
    with pytest.raises(RuntimeError, match="expected=2026-12-04\\.\\.2026-12-05"):
        require_fresh(date(2026, 12, 6), date(2026, 12, 5), max_lag_days=1)


def test_aware_timestamps_are_normalized_to_hong_kong_time():
    from daily_freshness import as_date

    assert as_date(pd.NaT) is None
    assert as_date("2026-12-03T16:30:00+00:00") == date(2026, 12, 4)
    assert as_date(pd.Timestamp("2026-12-03 16:30", tz="UTC")) == date(2026, 12, 4)
    assert as_date(pd.Timestamp("2026-12-05 00:30", tz="UTC")) == date(2026, 12, 5)
    assert is_fresh(pd.Timestamp("2026-12-04"), pd.Timestamp("2026-12-05"))


def test_guard_refreshes_when_data_cutoff_is_stale():
    from daily_freshness import should_refresh

    assert not should_refresh(
        today=date(2026, 12, 5),
        build_date=date(2026, 12, 5),
        asset_date=date(2026, 12, 5),
        data_date=date(2026, 12, 4),
    )
    assert should_refresh(
        today=date(2026, 12, 5),
        build_date=date(2026, 12, 5),
        asset_date=date(2026, 12, 5),
        data_date=date(2026, 12, 3),
    )
    assert should_refresh(
        today=date(2026, 12, 5),
        build_date=date(2026, 12, 4),
        asset_date=date(2026, 12, 5),
        data_date=date(2026, 12, 4),
    )


def test_fetch_slice_rejects_incomplete_page(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: {"count": 2, "data": [{"id": "one"}]})
    with pytest.raises(RuntimeError, match="returned 1 rows, expected 2"):
        daily.fetch_slice(
            session=object(),
            post_type="Sale",
            start=date(2026, 12, 4),
            end=date(2026, 12, 4),
            raw_dir=tmp_path / "raw",
            pace=0,
        )


def test_force_bypasses_only_the_idempotency_gate():
    from daily_freshness import should_refresh

    assert should_refresh(
        today=date(2026, 12, 5),
        build_date=date(2026, 12, 5),
        asset_date=date(2026, 12, 5),
        data_date=date(2026, 12, 4),
        force=True,
    )


def test_validate_fresh_frames_requires_both_sides_and_dates():
    good = pd.DataFrame(
        [{"source_record_id": f"g{i}", "analysis_date": pd.Timestamp("2026-12-04")} for i in range(10)]
    )
    stale = pd.DataFrame(
        [{"source_record_id": f"s{i}", "analysis_date": pd.Timestamp("2026-12-03")} for i in range(10)]
    )
    assert validate_fresh_frames({"Sale": good, "Rent": good}, date(2026, 12, 5)) == {
        "Sale": "2026-12-04",
        "Rent": "2026-12-04",
    }
    with pytest.raises(RuntimeError, match="Rent records"):
        validate_fresh_frames({"Sale": good, "Rent": good.iloc[:1]}, date(2026, 12, 5))
    with pytest.raises(RuntimeError, match="upstream data is stale"):
        validate_fresh_frames({"Sale": good, "Rent": stale}, date(2026, 12, 5))


def test_incomplete_page_is_not_cached_and_retry_can_succeed(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    responses = iter([
        {"count": 2, "data": []},
        {"count": 2, "data": [{"id": "one"}]},
        {"count": 2, "data": []},
        {"count": 2, "data": [{"id": "one"}, {"id": "two"}]},
    ])
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: next(responses))
    raw_dir = tmp_path / "raw"
    with pytest.raises(RuntimeError, match="returned 1 rows, expected 2"):
        daily.fetch_slice(object(), "Sale", date(2026, 12, 4), date(2026, 12, 4), raw_dir, 0)
    assert not list(raw_dir.rglob("*.json.gz"))
    assert len(daily.fetch_slice(object(), "Sale", date(2026, 12, 4), date(2026, 12, 4), raw_dir, 0)) == 2
    assert len(list(raw_dir.rglob("*.json.gz"))) == 1


def test_cached_page_count_mismatch_is_invalidated_and_refetched(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    cached = raw_dir / "p00000.json.gz"
    cached.write_bytes(gzip.compress(json.dumps({
        "count": 1,
        "padding": "".join(f"{i:08x}" for i in range(100)),
        "data": [{"id": "one"}, {"id": "two"}],
    }).encode()))
    responses = iter([
        {"count": 2, "data": []},
        {"count": 2, "data": [{"id": "one"}, {"id": "two"}]},
    ])
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: next(responses))
    assert len(daily.fetch_slice(object(), "Sale", date(2026, 12, 4), date(2026, 12, 4), raw_dir, 0)) == 2
    with gzip.open(cached, "rt", encoding="utf-8") as fh:
        assert json.load(fh)["count"] == 2


def test_map_fresh_cutoff_prefers_complete_fresh_metadata_and_fails_closed():
    from daily_freshness import map_fresh_cutoff

    assert map_fresh_cutoff({"full_window": "1990-01-12 ~ 2026-12-03"}) == date(2026, 12, 3)
    assert map_fresh_cutoff({
        "fresh_date_max": "2026-12-03",
        "fresh_date_max_by_type": {"Sale": "2026-12-04", "Rent": "2026-12-03"},
        "full_window": "1990-01-12 ~ 2026-12-04",
    }) == date(2026, 12, 3)
    assert map_fresh_cutoff({
        "fresh_date_max": "2026-12-04",
        "fresh_date_max_by_type": {"Sale": "2026-12-03", "Rent": "2026-12-04"},
        "full_window": "1990-01-12 ~ 2026-12-04",
    }) is None
    assert map_fresh_cutoff({
        "fresh_date_max": "2026-12-04",
        "fresh_date_max_by_type": {"Sale": "bad", "Rent": "2026-12-04"},
        "full_window": "1990-01-12 ~ 2026-12-04",
    }) is None


def test_partial_nat_records_do_not_count_toward_side_sample_gate():
    dated = pd.DataFrame(
        [{"source_record_id": f"d{i}", "analysis_date": pd.Timestamp("2026-12-04")} for i in range(9)]
    )
    missing = pd.DataFrame(
        [{"source_record_id": f"m{i}", "analysis_date": pd.NaT} for i in range(10)]
    )
    side = pd.concat([dated, missing], ignore_index=True)
    with pytest.raises(RuntimeError, match="dated Sale records"):
        validate_fresh_frames({"Sale": side}, date(2026, 12, 5))


def test_validate_fresh_frames_handles_empty_side_without_keyerror():
    with pytest.raises(RuntimeError, match="0 dated Sale records"):
        validate_fresh_frames({"Sale": pd.DataFrame()}, date(2026, 12, 5))


def test_map_fresh_cutoff_rejects_future_side_when_today_is_known():
    from daily_freshness import map_fresh_cutoff

    payload = {
        "fresh_date_max": "2026-12-05",
        "fresh_date_max_by_type": {"Sale": "2026-12-06", "Rent": "2026-12-05"},
        "full_window": "1990-01-12 ~ 2026-12-06",
    }
    assert map_fresh_cutoff(payload, today=date(2026, 12, 5)) is None


def test_corrupt_cache_is_invalidated_and_refetched(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    cached = raw_dir / "p00000.json.gz"
    cached.write_bytes(b"not-a-gzip-page" * 20)
    responses = iter([
        {"count": 2, "data": []},
        {"count": 2, "data": [{"id": "one"}, {"id": "two"}]},
    ])
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: next(responses))
    assert len(daily.fetch_slice(object(), "Sale", date(2026, 12, 4), date(2026, 12, 4), raw_dir, 0)) == 2
    with gzip.open(cached, "rt", encoding="utf-8") as fh:
        assert json.load(fh)["count"] == 2


def test_build_artifacts_exposes_freshness_metadata():
    from build_artifacts import fresh_map_metadata

    metadata = fresh_map_metadata({
        "fresh_date_max": "2026-12-04",
        "fresh_date_max_by_type": {"Sale": "2026-12-04", "Rent": "2026-12-03"},
    })
    assert metadata == {
        "fresh_date_max": "2026-12-04",
        "fresh_date_max_by_type": {"Sale": "2026-12-04", "Rent": "2026-12-03"},
    }


def test_main_does_not_write_output_when_fresh_data_is_stale(tmp_path, monkeypatch):
    import itertools
    import update_hk_daily as daily

    ids = itertools.count()
    def fake_fetch(_session, post_type, _start, _end, _raw_dir, _pace, *, allow_empty=False):
        return [
            {"id": f"{post_type}-{next(ids)}", "analysis_date": "2026-12-03"}
            for _ in range(10)
        ]
    def fake_build(records):
        return pd.DataFrame([
            {"source_record_id": row["id"], "analysis_date": pd.Timestamp(row["analysis_date"])}
            for row in records
        ])
    out = tmp_path / "stale.parquet"
    monkeypatch.setattr(daily, "fetch_slice", fake_fetch)
    monkeypatch.setattr(daily, "build_dataframe", fake_build)
    monkeypatch.setattr(daily, "load_base", lambda _path: pd.DataFrame())
    monkeypatch.setattr(daily, "RAW_ROOT", tmp_path / "raw")
    monkeypatch.setattr(daily, "hk_today", lambda: date(2026, 12, 5))
    monkeypatch.setattr(sys, "argv", [
        "update_hk_daily.py", "--snapshot", "2026-12-05", "--out", str(out)
    ])
    with pytest.raises(RuntimeError, match="upstream data is stale"):
        daily.main()
    assert not out.exists()


def test_truncated_gzip_cache_is_invalidated_and_refetched(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    cached = raw_dir / "p00000.json.gz"
    blob = json.dumps({
        "count": 2,
        "padding": "".join(f"{i:08x}" for i in range(100)),
        "data": [{"id": "one"}, {"id": "two"}],
    }).encode()
    cached.write_bytes(gzip.compress(blob)[:-5])
    responses = iter([
        {"count": 2, "data": []},
        {"count": 2, "data": [{"id": "one"}, {"id": "two"}]},
    ])
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: next(responses))
    assert len(daily.fetch_slice(object(), "Sale", date(2026, 12, 4), date(2026, 12, 4), raw_dir, 0)) == 2


@pytest.mark.parametrize("count_value", ["bad", None])
def test_invalid_cached_count_is_invalidated_and_refetched(tmp_path, monkeypatch, count_value):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    cached = raw_dir / "p00000.json.gz"
    body = {
        "padding": "".join(f"{i:08x}" for i in range(100)),
        "data": [{"id": "one"}, {"id": "two"}],
    }
    if count_value is not None:
        body["count"] = count_value
    cached.write_bytes(gzip.compress(json.dumps(body).encode()))
    responses = iter([
        {"count": 2, "data": []},
        {"count": 2, "data": [{"id": "one"}, {"id": "two"}]},
    ])
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: next(responses))
    assert len(daily.fetch_slice(object(), "Sale", date(2026, 12, 4), date(2026, 12, 4), raw_dir, 0)) == 2


def test_fetch_slice_requests_day30_for_recent_sale_data(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    payloads = []
    def fake_request(_session, payload):
        payloads.append(payload)
        if len(payloads) == 1:
            return {"count": 1, "data": []}
        return {"count": 1, "data": [{"id": "one"}]}
    monkeypatch.setattr(daily, "request_json", fake_request)
    rows = daily.fetch_slice(
        object(), "Sale", date(2026, 12, 6), date(2026, 12, 7),
        tmp_path / "raw", 0,
    )
    assert rows == [{"id": "one"}]
    assert [p["day"] for p in payloads] == ["Day30", "Day30"]
    manifest = pd.read_csv(tmp_path / "raw" / "manifest.csv")
    assert set(manifest["day"]) == {"Day30"}
    assert set(manifest["query_version"]) == {"day30-v1"}


def test_day30_window_arguments_are_bounded():
    validate_window_args(30, 7)
    with pytest.raises(ValueError, match="--days must be between 1 and 30"):
        validate_window_args(31, 7)
    with pytest.raises(ValueError, match="--days must be between 1 and 30"):
        validate_window_args(0, 7)
    with pytest.raises(ValueError, match="--chunk-days must be at least 1"):
        validate_window_args(30, 0)


def test_day30_cache_namespace_is_versioned(tmp_path):
    path = raw_slice_dir(tmp_path, "Sale", date(2026, 12, 6), date(2026, 12, 7))
    assert path == tmp_path / "day30-v1" / "sale" / "2026-12-06_2026-12-07"


def test_snapshot_window_must_be_within_day30():
    validate_snapshot_window(date(2026, 12, 7), date(2026, 12, 7), 30)
    with pytest.raises(ValueError, match="current Day30 window"):
        validate_snapshot_window(date(2026, 11, 7), date(2026, 12, 7), 30)
    with pytest.raises(ValueError, match="current Day30 window"):
        validate_snapshot_window(date(2026, 12, 8), date(2026, 12, 7), 30)
    with pytest.raises(ValueError, match="current Day30 window"):
        validate_snapshot_window(date(2026, 12, 6), date(2026, 12, 7), 30)


def test_zero_result_slice_is_recorded_and_rejected(tmp_path, monkeypatch):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: {"count": 0, "data": []})
    raw_dir = tmp_path / "raw"
    with pytest.raises(RuntimeError, match="returned zero records"):
        daily.fetch_slice(object(), "Sale", date(2026, 12, 6), date(2026, 12, 7), raw_dir, 0)
    manifest = pd.read_csv(raw_dir / "manifest.csv")
    assert manifest[["day", "query_version", "status"]].to_dict("records") == [{
        "day": "Day30",
        "query_version": "day30-v1",
        "status": "empty",
    }]


def test_can_slice_be_empty_only_for_short_trailing_slices():
    snapshot = date(2026, 12, 26)
    for span in range(1, 5):
        start = snapshot - timedelta(days=span - 1)
        assert can_slice_be_empty(start, snapshot, snapshot)
    assert not can_slice_be_empty(date(2026, 12, 22), snapshot, snapshot)  # 5 days
    assert not can_slice_be_empty(date(2026, 12, 20), snapshot, snapshot)  # 7 days
    assert not can_slice_be_empty(date(2026, 12, 18), date(2026, 12, 24), snapshot)  # non-trailing 7d
    assert not can_slice_be_empty(date(2026, 12, 24), date(2026, 12, 25), snapshot)  # non-trailing 2d
    assert not can_slice_be_empty(date(2026, 12, 27), snapshot, snapshot)  # reversed


@pytest.mark.parametrize("post_type", ["Sale", "Rent"])
def test_fetch_slice_allows_explicit_empty_trailing_slice_and_records_manifest(
    tmp_path, monkeypatch, post_type
):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: {"count": 0, "data": []})
    raw_dir = tmp_path / "raw"
    rows = daily.fetch_slice(
        object(),
        post_type,
        date(2026, 12, 25),
        date(2026, 12, 26),
        raw_dir,
        0,
        allow_empty=True,
    )
    assert rows == []
    manifest = pd.read_csv(raw_dir / "manifest.csv")
    assert manifest[["post_type", "day", "query_version", "count", "status"]].to_dict("records") == [{
        "post_type": post_type,
        "day": "Day30",
        "query_version": "day30-v1",
        "count": 0,
        "status": "empty",
    }]


@pytest.mark.parametrize(
    "bad_payload",
    [
        None,
        [],
        {},
        {"count": None, "data": []},
        {"count": -1, "data": []},
        {"count": True, "data": []},
        {"count": "0", "data": []},
        {"count": 0},
        {"count": 0, "data": None},
        {"count": 0, "data": [{"id": "unexpected"}]},
    ],
)
def test_fetch_slice_rejects_malformed_count_payload_even_when_allow_empty(
    tmp_path, monkeypatch, bad_payload
):
    import update_hk_daily as daily

    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: bad_payload)
    with pytest.raises(RuntimeError):
        daily.fetch_slice(
            object(),
            "Sale",
            date(2026, 12, 25),
            date(2026, 12, 26),
            tmp_path / "raw",
            0,
            allow_empty=True,
        )


def test_freshness_floor_skips_hk_weekends_and_public_holidays():
    # Normal weekend: Sun Dec 20 and Mon Dec 21 accept Fri Dec 18, reject Thu Dec 17
    assert freshness_floor(date(2026, 12, 20), 1) == date(2026, 12, 18)
    assert freshness_floor(date(2026, 12, 21), 1) == date(2026, 12, 18)
    assert is_fresh(date(2026, 12, 18), date(2026, 12, 20), max_lag_days=1)
    assert not is_fresh(date(2026, 12, 17), date(2026, 12, 20), max_lag_days=1)
    # Tue Dec 22 immediately requires Mon Dec 21
    assert freshness_floor(date(2026, 12, 22), 1) == date(2026, 12, 21)
    assert not is_fresh(date(2026, 12, 18), date(2026, 12, 22), max_lag_days=1)

    # Christmas 2026 (Fri Dec 25, Sat Dec 26, Sun Dec 27): floor stays at Thu Dec 24 through Mon Dec 28
    assert is_hk_public_holiday(date(2026, 12, 25))
    assert not is_hk_working_day(date(2026, 12, 25))
    assert not is_hk_working_day(date(2026, 12, 26))
    for snap in (date(2026, 12, 25), date(2026, 12, 26), date(2026, 12, 27), date(2026, 12, 28)):
        assert freshness_floor(snap, 1) == date(2026, 12, 24)
        assert is_fresh(date(2026, 12, 24), snap, max_lag_days=1)
        assert not is_fresh(date(2026, 12, 23), snap, max_lag_days=1)
    assert freshness_floor(date(2026, 12, 29), 1) == date(2026, 12, 28)

    # Easter + Ching Ming 2026 (Fri Apr 3 .. Tue Apr 7 off -> floor is Thu Apr 2 through Wed Apr 8)
    for snap in (
        date(2026, 4, 3),
        date(2026, 4, 4),
        date(2026, 4, 5),
        date(2026, 4, 6),
        date(2026, 4, 7),
        date(2026, 4, 8),
    ):
        assert freshness_floor(snap, 1) == date(2026, 4, 2)
    assert freshness_floor(date(2026, 4, 9), 1) == date(2026, 4, 8)

    # Lunar New Year 2026 (Tue Feb 17 .. Thu Feb 19) & 2027 (Sat Feb 6 .. Tue Feb 9)
    assert freshness_floor(date(2026, 2, 20), 1) == date(2026, 2, 16)
    assert freshness_floor(date(2027, 2, 10), 1) == date(2027, 2, 5)

    # Future year fallback (2028 Easter: Fri Apr 14 .. Mon Apr 17; Christmas Mon Dec 25 .. Tue Dec 26)
    assert freshness_floor(date(2028, 4, 18), 1) == date(2028, 4, 13)
    assert freshness_floor(date(2028, 12, 27), 1) == date(2028, 12, 22)


def test_guard_treats_holiday_published_cutoff_as_fresh_and_idempotent():
    from daily_freshness import map_fresh_cutoff, should_refresh

    payload = {
        "fresh_date_max": "2026-12-24",
        "fresh_date_max_by_type": {"Sale": "2026-12-24", "Rent": "2026-12-25"},
        "full_window": "1990-01-12 ~ 2026-12-25",
    }
    cutoff = map_fresh_cutoff(payload, today=date(2026, 12, 26))
    assert cutoff == date(2026, 12, 24)
    assert not should_refresh(
        today=date(2026, 12, 26),
        build_date=date(2026, 12, 26),
        asset_date=date(2026, 12, 26),
        data_date=cutoff,
    )
    # Next operating day's follower (Tue Dec 29) requires Mon Dec 28 -> must refresh
    assert map_fresh_cutoff(payload, today=date(2026, 12, 29)) is None


def _stub_build_dataframe(records: list[dict]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame()
    return pd.DataFrame([
        {
            "source_record_id": row["id"],
            "analysis_date": pd.Timestamp(row["analysis_date"]),
            "registration_date": pd.Timestamp(row["analysis_date"]),
            "listing_type": row["listing_type"],
            "data_source": "AC",
            "estate_name": "Estate A",
            "bldg_grp_id": "G1",
        }
        for row in records
    ])


def test_main_succeeds_on_holiday_empty_trailing_slice_for_sale_and_rent(tmp_path, monkeypatch):
    import update_hk_daily as daily

    def fake_request(_session, payload):
        post_type = payload["postType"]
        start = payload["insOrRegDateTimeRange"]["start"]
        end = payload["insOrRegDateTimeRange"]["end"]
        # Both Sale and Rent return explicit 0 on the Christmas trailing 2-day slice
        if start == "2026-12-25" and end == "2026-12-26":
            return {"count": 0, "data": []}
        listing_type = "sale" if post_type == "Sale" else "rent"
        rows = [
            {
                "id": f"{post_type}-{start}-{end}-{i}",
                "analysis_date": end,
                "listing_type": listing_type,
            }
            for i in range(4)
        ]
        if payload["size"] == 1:
            return {"count": len(rows), "data": rows[:1]}
        return {"count": len(rows), "data": rows}

    out = tmp_path / "latest.parquet"
    summary_dir = tmp_path / "data/normalized/centaline"
    summary_dir.mkdir(parents=True)
    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "RAW_ROOT", tmp_path / "data/raw/centaline/daily")
    monkeypatch.setattr(daily, "LATEST_SUMMARY", summary_dir / "transactions_full_latest.summary.json")
    monkeypatch.setattr(daily, "request_json", fake_request)
    monkeypatch.setattr(daily, "build_dataframe", _stub_build_dataframe)
    monkeypatch.setattr(daily, "load_base", lambda _path: pd.DataFrame())
    monkeypatch.setattr(daily, "hk_today", lambda: date(2026, 12, 26))
    monkeypatch.setattr(sys, "argv", [
        "update_hk_daily.py",
        "--snapshot", "2026-12-26",
        "--days", "30",
        "--chunk-days", "7",
        "--pace", "0",
        "--out", str(out),
    ])
    assert daily.main() == 0
    assert out.exists()
    summary = json.loads((summary_dir / "transactions_full_latest.summary.json").read_text())
    assert summary["fresh_date_max"] == "2026-12-24"
    assert summary["fresh_date_max_by_type"] == {"Sale": "2026-12-24", "Rent": "2026-12-24"}
    assert summary["source_unique_records"] == {"Sale": 16, "Rent": 16}


def test_main_rejects_empty_non_trailing_7day_slice(tmp_path, monkeypatch):
    import update_hk_daily as daily

    def fake_request(_session, payload):
        start = payload["insOrRegDateTimeRange"]["start"]
        end = payload["insOrRegDateTimeRange"]["end"]
        if start == "2026-12-11" and end == "2026-12-17":
            return {"count": 0, "data": []}
        rows = [
            {"id": f"{payload['postType']}-{start}-{i}", "analysis_date": end, "listing_type": "sale"}
            for i in range(4)
        ]
        if payload["size"] == 1:
            return {"count": len(rows), "data": rows[:1]}
        return {"count": len(rows), "data": rows}

    out = tmp_path / "latest.parquet"
    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "RAW_ROOT", tmp_path / "data/raw/centaline/daily")
    monkeypatch.setattr(daily, "request_json", fake_request)
    monkeypatch.setattr(daily, "build_dataframe", _stub_build_dataframe)
    monkeypatch.setattr(daily, "load_base", lambda _path: pd.DataFrame())
    monkeypatch.setattr(daily, "hk_today", lambda: date(2026, 12, 26))
    monkeypatch.setattr(sys, "argv", [
        "update_hk_daily.py",
        "--snapshot", "2026-12-26",
        "--days", "30",
        "--chunk-days", "7",
        "--pace", "0",
        "--out", str(out),
    ])
    with pytest.raises(RuntimeError, match="Sale 2026-12-11\\.\\.2026-12-17 returned zero records"):
        daily.main()
    assert not out.exists()


def test_main_rejects_all_zero_short_window(tmp_path, monkeypatch):
    import update_hk_daily as daily

    out = tmp_path / "latest.parquet"
    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "RAW_ROOT", tmp_path / "data/raw/centaline/daily")
    monkeypatch.setattr(daily, "request_json", lambda *_args, **_kwargs: {"count": 0, "data": []})
    monkeypatch.setattr(daily, "build_dataframe", _stub_build_dataframe)
    monkeypatch.setattr(daily, "load_base", lambda _path: pd.DataFrame())
    monkeypatch.setattr(daily, "hk_today", lambda: date(2026, 12, 26))
    monkeypatch.setattr(sys, "argv", [
        "update_hk_daily.py",
        "--snapshot", "2026-12-26",
        "--days", "4",
        "--chunk-days", "4",
        "--pace", "0",
        "--out", str(out),
    ])
    with pytest.raises(RuntimeError, match="no usable records"):
        daily.main()
    assert not out.exists()


def test_main_still_rejects_stale_workday_when_trailing_slice_is_empty(tmp_path, monkeypatch):
    import update_hk_daily as daily

    # Fri 2026-12-11 (normal workday): trailing slice 2026-12-10..2026-12-11 is empty,
    # leaving max analysis_date = 2026-12-09 which violates the Thu 2026-12-10 floor.
    def fake_request(_session, payload):
        post_type = payload["postType"]
        start = payload["insOrRegDateTimeRange"]["start"]
        end = payload["insOrRegDateTimeRange"]["end"]
        if start == "2026-12-10" and end == "2026-12-11":
            return {"count": 0, "data": []}
        listing_type = "sale" if post_type == "Sale" else "rent"
        rows = [
            {
                "id": f"{post_type}-{start}-{i}",
                "analysis_date": end,
                "listing_type": listing_type,
            }
            for i in range(4)
        ]
        if payload["size"] == 1:
            return {"count": len(rows), "data": rows[:1]}
        return {"count": len(rows), "data": rows}

    out = tmp_path / "latest.parquet"
    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "RAW_ROOT", tmp_path / "data/raw/centaline/daily")
    monkeypatch.setattr(daily, "request_json", fake_request)
    monkeypatch.setattr(daily, "build_dataframe", _stub_build_dataframe)
    monkeypatch.setattr(daily, "load_base", lambda _path: pd.DataFrame())
    monkeypatch.setattr(daily, "hk_today", lambda: date(2026, 12, 11))
    monkeypatch.setattr(sys, "argv", [
        "update_hk_daily.py",
        "--snapshot", "2026-12-11",
        "--days", "30",
        "--chunk-days", "7",
        "--pace", "0",
        "--out", str(out),
    ])
    with pytest.raises(RuntimeError, match="upstream data is stale"):
        daily.main()
    assert not out.exists()


def test_main_allows_4day_easter_holiday_trailing_slice(tmp_path, monkeypatch):
    import update_hk_daily as daily

    # Easter 2026: snapshot=2026-04-06 with chunk_days=13 -> slices [Mar 8..20, Mar 21..Apr 2, Apr 3..Apr 6 (4d)]
    def fake_request(_session, payload):
        post_type = payload["postType"]
        start = payload["insOrRegDateTimeRange"]["start"]
        end = payload["insOrRegDateTimeRange"]["end"]
        if start == "2026-04-03" and end == "2026-04-06":
            return {"count": 0, "data": []}
        listing_type = "sale" if post_type == "Sale" else "rent"
        rows = [
            {
                "id": f"{post_type}-{start}-{i}",
                "analysis_date": end,
                "listing_type": listing_type,
            }
            for i in range(6)
        ]
        if payload["size"] == 1:
            return {"count": len(rows), "data": rows[:1]}
        return {"count": len(rows), "data": rows}

    out = tmp_path / "latest.parquet"
    summary_dir = tmp_path / "data/normalized/centaline"
    summary_dir.mkdir(parents=True)
    monkeypatch.setattr(daily, "ROOT", tmp_path)
    monkeypatch.setattr(daily, "RAW_ROOT", tmp_path / "data/raw/centaline/daily")
    monkeypatch.setattr(daily, "LATEST_SUMMARY", summary_dir / "transactions_full_latest.summary.json")
    monkeypatch.setattr(daily, "request_json", fake_request)
    monkeypatch.setattr(daily, "build_dataframe", _stub_build_dataframe)
    monkeypatch.setattr(daily, "load_base", lambda _path: pd.DataFrame())
    monkeypatch.setattr(daily, "hk_today", lambda: date(2026, 4, 6))
    monkeypatch.setattr(sys, "argv", [
        "update_hk_daily.py",
        "--snapshot", "2026-04-06",
        "--days", "30",
        "--chunk-days", "13",
        "--pace", "0",
        "--out", str(out),
    ])
    assert daily.main() == 0
    assert out.exists()
    summary = json.loads((summary_dir / "transactions_full_latest.summary.json").read_text())
    assert summary["fresh_date_max"] == "2026-04-02"
