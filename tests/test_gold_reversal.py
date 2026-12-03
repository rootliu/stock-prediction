import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml-service"))
from models import gold_feed as feed, gold_reversal as model


def test_future_invariance_and_nonoverlap():
    dates = pd.bdate_range("2022-01-01", periods=640)
    bars = pd.DataFrame(dict(date=dates, close=np.arange(640) + 500.))
    hist = model.history(bars, dates[-6])
    before = model.estimate(hist, 10)
    bars.loc[bars.date > dates[-6], "close"] = 0.01
    assert model.estimate(model.history(bars, dates[-6]), 10) == before
    assert before["challenger_n"] == 50
    assert before["challenger_signal"] == "up"
    assert sum(before["challenger_"+k] for k in ["up", "flat", "down"]) == pytest.approx(1)


def test_rare_shock_is_not_automatically_a_buy(monkeypatch):
    dates = pd.bdate_range("2024-01-01", periods=100)
    bars = pd.DataFrame(dict(date=dates, close=[100.]*99+[90.]))
    rows = [{"model_details": {"horizon_days": 1}, "close": 92., "confidence": 51}]
    a = model.annotate(bars, dates[-1], rows)[0]
    assert a["challenger_state"] == "down_shock"
    assert a["challenger_n"] == 0 and a["challenger_signal"] == "watch"
    assert a["challenger_up"] == a["challenger_down"]
    assert {k: v for k, v in a.items() if not k.startswith("challenger_")} == rows[0]
    monkeypatch.setenv("GOLD_SHADOW_REVERSAL", "0")
    assert model.annotate(bars, dates[-1], rows) is rows


def test_chart_rejects_only_completed_duplicates():
    dates = pd.to_datetime(["2026-12-01 00:00", "2026-12-02 09:00", "2026-12-02 16:00"], utc=True)
    assert list(feed._closed_quotes([91, 92, 93], dates, "close", pd.Timestamp("2026-12-01"))) == [91]
    with pytest.raises(feed.FeedError, match="duplicate completed"):
        feed._closed_quotes([91, 92, 93], dates, "close", pd.Timestamp("2026-12-02"))
