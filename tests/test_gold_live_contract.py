import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ml-service"), str(ROOT / "scripts")]
from models import gold_feed as feed, gold_shadow as shadow
import gold_daily
import gold_publish as pub


def clock(text):
    return pd.Timestamp(text, tz="Asia/Shanghai")


def test_closed_sessions_not_partial_bars():
    assert feed.expected(clock("2026-11-23 15:59"), "shfe") == pd.Timestamp("2026-11-20")
    assert feed.expected(clock("2026-10-06 20:00"), "shfe") == pd.Timestamp("2026-09-30")
    assert feed.expected(clock("2026-11-27 08:01"), "vix") == pd.Timestamp("2026-11-25")
    assert feed.expected(clock("2026-11-27 08:01"), "comex") == pd.Timestamp("2026-11-26")
    assert feed.expected(clock("2026-11-25 07:59"), "comex") == pd.Timestamp("2026-11-23")
    with pytest.raises(feed.FeedError, match="calendar"):
        feed.expected(clock("2028-02-01 20:00"), "shfe")
    assert feed.target_after(feed.expected(clock("2026-11-23 09:00"), "shfe")) == "2026-11-25"
    with pytest.raises(ValueError):
        feed.target_after(pd.Timestamp("2026-11-20"), -1)


def test_2027_exchange_holidays():
    closed_shfe = ("2027-01-01", "2027-02-05", "2027-02-12", "2027-04-05",
                   "2027-05-05", "2027-06-09", "2027-09-15", "2027-10-07")
    open_shfe = ("2027-01-04", "2027-02-15", "2027-04-06", "2027-05-06",
                 "2027-06-10", "2027-09-16", "2027-10-08")
    assert all(not feed.session(pd.Timestamp(day), "shfe") for day in closed_shfe)
    assert all(feed.session(pd.Timestamp(day), "shfe") for day in open_shfe)
    assert feed.expected(clock("2027-02-08 20:00"), "shfe") == pd.Timestamp("2027-02-04")
    closed_us = ("2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
                 "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24")
    assert all(not feed.session(pd.Timestamp(day), "vix") for day in closed_us)


def test_cross_year_horizon_uses_verified_shfe_calendar(monkeypatch):
    assert feed.target_after(pd.Timestamp("2026-12-25"), 5) == "2027-01-04"
    monkeypatch.syspath_prepend(str(ROOT))
    from run_gold_analysis import build_future_trade_dates
    future, meta = build_future_trade_dates(pd.Timestamp("2026-12-25"), "2027-01-04")
    assert list(future.strftime("%Y-%m-%d")) == [
        "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04",
    ]
    assert meta["target_end_is_trade_day"]
    assert meta["calendar_source"] == "SHFE_official_2026_2027"


def test_default_forecast_spans_year_end(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from run_gold_analysis import build_future_trade_dates

    assert feed.target_after("2026-12-29") == "2027-01-04"
    assert feed.target_after("2027-02-04", 1) == "2027-02-15"
    assert feed.expected(clock("2027-01-04 09:00"), "shfe") == pd.Timestamp("2026-12-31")
    assert feed.expected(clock("2027-01-19 08:00"), "vix") == pd.Timestamp("2027-01-15")
    assert feed.expected(clock("2027-01-19 08:00"), "comex") == pd.Timestamp("2027-01-18")
    dates, info = build_future_trade_dates(pd.Timestamp("2026-12-30"), feed.target_after("2026-12-30"))
    assert dates.strftime("%Y-%m-%d").tolist() == ["2026-12-31", "2027-01-04", "2027-01-05"]
    assert info["calendar_source"] == "SHFE_official_2026_2027"
    with pytest.raises(feed.FeedError, match="calendar"):
        feed.target_after("2027-12-31")


def fail(*_):
    raise RuntimeError("rate limited")


def test_direct_morning_uses_validated_origin_cache_without_downgrading_it(tmp_path):
    dates = pd.bdate_range(end="2026-12-17", periods=300)
    batch = pd.DataFrame(dict(date=dates, close=4000.))
    path = tmp_path / "comex.csv"
    batch.to_csv(path, index=False)
    before = path.read_bytes()
    opts = dict(now=clock("2026-12-18 09:00"), folder=tmp_path, backup=fail)
    frames, audit = feed.load({"comex": lambda: pytest.fail("unexpected fetch")},
                              as_of_shfe_close=True, **opts)
    assert frames["comex"].date.max() == pd.Timestamp("2026-12-16")
    assert audit["comex"]["as_of"] == "2026-12-17T16:00:00+08:00"
    assert audit["comex"]["source"] == "cache"
    assert path.read_bytes() == before
    batch.iloc[:-1].to_csv(path, index=False)
    with pytest.raises(feed.FeedError, match="expected 2026-12-17"):
        feed.load({"comex": fail}, **opts)
    assert feed.load({"comex": fail}, as_of_shfe_close=True, **opts)[1]["comex"]["source"] == "cache"
    batch.iloc[:-2].to_csv(path, index=False)
    with pytest.raises(feed.FeedError, match="expected 2026-12-16"):
        feed.load({"comex": fail}, as_of_shfe_close=True, **opts)
    frames, audit = feed.load({"comex": lambda: batch}, as_of_shfe_close=True, **opts)
    assert audit["comex"]["source"] == "primary"
    assert frames["comex"].date.max() == pd.Timestamp("2026-12-16")


def test_chart_retry_only_on_timeout(monkeypatch):
    calls = []
    def timeout(*args, **kwargs):
        calls.append(args[0])
        raise feed.requests.Timeout()
    monkeypatch.setattr(feed.requests, "get", timeout)
    with pytest.raises(feed.requests.Timeout):
        feed.chart("comex", clock("2026-12-18 16:00"))
    assert len(calls) == 2
    def invalid(*args, **kwargs):
        calls.append(args[0])
        raise feed.requests.HTTPError()
    monkeypatch.setattr(feed.requests, "get", invalid)
    with pytest.raises(feed.requests.HTTPError):
        feed.chart("comex", clock("2026-12-18 16:00"))
    assert len(calls) == 3


def test_watch_summary_explains_price_probability_conflict(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from run_gold_analysis import _direction_note
    pred = dict(direction_signal="watch", calibration_count=27,
                confidence_reasons="price_probability_disagreement|weak_direction_evidence")
    note = _direction_note(pred)
    assert "观望" in note and "点预测与方向概率不一致" in note and "27 例" in note
    assert not _direction_note({"direction_signal": "supported"})
    assert not _direction_note({})


def test_same_instrument_backup_fresh_cache_and_per_field_staleness(tmp_path):
    dates = pd.bdate_range(end="2026-11-23", periods=300)
    batch = pd.DataFrame(dict(date=dates, vix=16., dxy=90., us10y=4.))
    bad = batch.copy()
    bad.loc[bad.date == "2026-11-20", "vix"] = None
    options = dict(now=clock("2026-11-23 20:00"), folder=tmp_path)
    frames, evidence = feed.load({"cross": lambda: bad}, backup=lambda name: batch, **options)
    assert frames["cross"].date.max() == pd.Timestamp("2026-11-20")
    assert evidence["cross"]["source"] == "yahoo-chart"
    assert "vix" in evidence["cross"]["fallback_reasons"][0]
    _, cached = feed.load({"cross": fail}, backup=fail, **options)
    assert cached["cross"]["source"] == "cache"
    assert cached["cross"]["sha256"] == evidence["cross"]["sha256"]
    with pytest.raises(feed.FeedError, match="2026-11-23"):
        feed.load({"cross": fail}, backup=fail, now=clock("2026-11-24 20:00"), folder=tmp_path)


def test_shadow_cannot_use_future_labels_or_same_session_us_close():
    dates = pd.bdate_range(end="2026-11-23", periods=30)
    t = dates[-1]
    g = pd.DataFrame(dict(date=dates, open=99., high=101., low=98., close=100.))
    us = pd.DataFrame(dict(date=dates, close=[100.]*29+[1.]))
    signals = shadow.features(g, us, t)
    assert signals["us_last_return_pct"] == 0
    cal = {"1": {"q_low": -2, "q_high": 3, "n": 69}}
    mature = pd.DataFrame(dict(origin_date=dates[-8:-2], target_date=dates[-7:-1],
                               horizon=1, residual=-5.))
    poison = mature.iloc[:1].assign(target_date=t+pd.Timedelta(days=1), residual=-10000)
    a = shadow.interval(cal, t, 1, 100, signals, mature)
    b = shadow.interval(cal, t, 1, 100, signals, pd.concat([mature, poison]))
    assert a == b and a["mature_n"] == 6 and a["point"] == 100


def test_failed_rerun_cannot_publish_old_prices_or_change_receipt(tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    monkeypatch.setenv("GOLD_DIRECT_ARCHIVE_DIR", str(archive))
    seen = []
    def success(cmd, **kwargs):
        run = Path(cmd[-1])
        seen.append(json.loads((run.parents[1] / "manifest.json").read_text())["status"])
        path = run / "gold_direct_scenario_test.json"
        path.write_text(json.dumps(dict(predictions=[{"close": 42}], latest_date="2026-11-20",
                                        latest_close=41, input_data=dict.fromkeys(feed.FIELDS, {"sha256": "abc"}))))
        for ext in ("md", "csv", "png"):
            path.with_suffix("." + ext).write_bytes(b"example")
        return SimpleNamespace(returncode=0)
    assert pub.issue(tmp_path, "2027-01-04", runner=success) == 0
    first = json.loads((tmp_path / "manifest.json").read_text())
    assert seen == ["running"] and first["status"] == "ok"
    for key, rel in first["files"].items():
        assert hashlib.sha256((tmp_path / rel).read_bytes()).hexdigest() == first["sha256"][key]
    assert pub.issue(tmp_path, "2027-01-04", runner=lambda *a, **k: SimpleNamespace(returncode=1)) == 2
    last = json.loads((tmp_path / "manifest.json").read_bytes())
    assert last["status"] == "no_forecast" and last["run_id"] != first["run_id"]
    assert len(list(archive.glob("*.json"))) == 2
    failed = json.loads((archive / (last["run_id"] + ".json")).read_bytes())
    assert failed["status"] == "no_forecast" and "predictions" not in failed
    scenario = tmp_path / first["files"]["scenario_json"]
    stored = pub.archive_run(scenario.parent, archive)
    assert json.loads(stored.read_bytes())["predictions"] == [{"close": 42}]
    assert not list(tmp_path.glob("scenario.*"))
    assert (tmp_path / first["files"]["scenario_json"]).exists()
    assert not list(tmp_path.rglob("delivery.json"))
    pub.acknowledge(tmp_path, first["run_id"], "test-receipt")
    pub.acknowledge(tmp_path, first["run_id"], "test-receipt")
    with pytest.raises(ValueError):
        pub.acknowledge(tmp_path, first["run_id"], "another")
    stored.write_bytes(b"{}")
    with pytest.raises(ValueError, match="conflict"):
        pub.archive_run(scenario.parent, archive)
    assert stored.read_bytes() == b"{}"
    scenario.write_bytes(b"{}")
    with pytest.raises(ValueError, match="checksum"):
        pub.archive_run(scenario.parent, archive)


def test_daily_live_retires_output_on_unexpected_failure(tmp_path, monkeypatch):
    (tmp_path / "gold_forecast.csv").write_text("stale")
    monkeypatch.setattr(sys, "argv", ["daily", "--live", "--out", str(tmp_path)])
    monkeypatch.setattr(gold_daily, "build_predictions_live", fail)
    assert gold_daily.main() == 4
    assert not (tmp_path / "gold_forecast.csv").exists()
    assert json.loads((tmp_path / "gold_prediction.json").read_text())["status"] == "no_forecast"


def test_history_requires_same_configuration_and_pre_target_issue(tmp_path, monkeypatch):
    key = pub.history_key(["--lookback", "240"])
    assert key != pub.history_key(["--lookback", "100"])
    monkeypatch.setenv("GOLD_HISTORY_KEY", key)
    for label, fingerprint, when in [
        ("usable", key, "2026-11-19T12:00:00Z"),
        ("wrong-model", "old", "2026-11-19T12:00:00Z"),
        ("too-late", key, "2026-11-20T09:00:00Z"),
    ]:
        run = tmp_path / label
        run.mkdir()
        bundle = json.dumps({"predictions": [{"date": "2026-11-20", "close": 750}]}).encode()
        (run / "scenario.json").write_bytes(bundle)
        (run / "manifest.json").write_text(json.dumps(dict(status="ok", model="direct/v1",
            origin="2026-11-19", history_key=fingerprint, generated_at=when,
            files={"scenario_json": "scenario.json"},
            sha256={"scenario_json": hashlib.sha256(bundle).hexdigest()})))
    actual = pd.DataFrame({"date": [pd.Timestamp("2026-11-20")], "close": [768.56]})
    history = shadow.issued_history(tmp_path, actual, pd.Timestamp("2026-11-23"))
    assert len(history) == 1 and history.residual.iloc[0] == pytest.approx(18.56)


def test_incomplete_formal_report_is_rejected_without_running_model(tmp_path):
    assert pub.issue(tmp_path, "2028-01-04", runner=lambda *a, **k: pytest.fail("ran model")) == 2
    assert pub.issue(tmp_path, "2026-11-26", ["--skip-cross-market"]) == 2
    assert json.loads((tmp_path / "manifest.json").read_text())["status"] == "no_forecast"
