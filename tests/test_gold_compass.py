import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import evaluate_gold_compass as ev
from models import gold_compass as model


@pytest.fixture
def daily():
    return pd.DataFrame(dict(date=pd.bdate_range("2023-01-02", periods=500),
                             close=1000. + np.arange(500) * .6))


def test_maturity_window_and_future_invariance(daily, monkeypatch):
    monkeypatch.delenv("GOLD_SHADOW_COMPASS", raising=False)
    hist = model.prepare(daily)
    assert model.estimate(hist, daily.date[129], 10)["compass_exposure"] == 0
    assert model.estimate(hist, daily.date[130], 10)["compass_exposure"] == .1
    origin = daily.date[400]
    before = model.estimate(hist, origin, 10)
    assert before["compass_exposure"] == 24
    assert before["compass_up"] == pytest.approx(33.5 / 44)
    assert before["compass_rule_probability"] == before["compass_up"]
    assert before["compass_direction"] == "up"
    assert before["compass_signal"] == "watch"
    assert sum(before[key] for key in ev.COMPASS) == pytest.approx(1)
    daily.loc[daily.date > origin, "close"] = 100.
    assert model.estimate(model.prepare(daily), origin, 10) == before
    row = dict(model_details={"horizon_days": 10})
    assert model.annotate(daily, origin, [row]) == [dict(row, **before)]


@pytest.mark.parametrize("move", [100, -100])
def test_shock_expires_after_last_trigger(daily, move):
    daily["close"] = 1000.
    daily.loc[150:, "close"] += move
    hist = model.prepare(daily)
    assert not hist.shock[149]
    assert hist.shock[150:164].all() and not hist.shock[164]
    assert (hist.side[150:164] == -np.sign(move)).all()
    assert hist.side[164] == np.sign(move)


def test_short_history_no_forced_direction(daily):
    a = model.estimate(model.prepare(daily), daily.date[90], 3)
    assert a["compass_state"] == "insufficient"
    assert a["compass_close"] == daily.close[90]
    assert a["compass_direction"] == "undecided" and a["compass_confidence"] is None
    assert a["compass_down"] == a["compass_up"] == .475
    assert a["compass_rule_probability"] is None and not a["compass_conflict"]


def test_reversed_calibration_preserves_rule_probability(daily):
    hist = model.prepare(daily)
    hist.side[:400] = -1
    result = model.estimate(hist, daily.date[400], 3)
    assert result["compass_conflict"] and result["compass_rule"] == 1
    assert result["compass_direction"] == "down"
    assert result["compass_rule_probability"] == result["compass_up"]
    assert result["compass_signal"] == "watch"


def test_invalid_sessions_and_horizons(daily):
    for frame in (daily.iloc[::-1], daily.iloc[[0, 0]], daily.assign(close=np.nan)):
        with pytest.raises(ValueError):
            model.prepare(frame)
    hist = model.prepare(daily)
    for origin, horizon in [("2001-05-01", 3), (daily.date[0], 1.5), (daily.date[0], 0)]:
        with pytest.raises(ValueError):
            model.estimate(hist, origin, horizon)


def test_pair_and_score(daily):
    rows = pd.DataFrame([dict(origin_date=daily.date[i], target_date=daily.date[i+2],
                              horizon=2, origin_close=daily.close[i], actual_close=daily.close[i+2],
                              actual_delta=1.2, pred_close=daily.close[i] - 1) for i in range(420, 426)])
    paired = ev.pair(daily, rows)
    assert ev.nonoverlapping(paired).index.tolist() == [0, 2, 4]
    result = ev.score(paired, "compass", "compass_close", ev.COMPASS)
    assert result["sign_hits"] == result["high_hits"] == 6
    assert result["rule_hits"] == result["rule_n"] == 6 and result["flips"] == 0
    assert result["brier"] < result["prior_brier"]
    with pytest.raises(ValueError, match="vector"):
        ev.score(paired.assign(compass_up=.2), "compass", "compass_close", ev.COMPASS)
    with pytest.raises(ValueError, match="origin price"):
        ev.pair(daily, rows.assign(origin_close=rows.origin_close + 1, actual_delta=.2))
    with pytest.raises(ValueError, match="misaligned"):
        ev.pair(daily, rows.assign(horizon=3))


def test_direct_report_and_rollback(daily, monkeypatch, tmp_path):
    from run_gold_analysis import _write_report_outputs
    monkeypatch.setenv("GOLD_SHADOW_REVERSAL", "0")
    row = dict(date="2025-01-01", close=1300., confidence=45., direction="up",
               direction_signal="watch", range_low=1290., range_high=1310.,
               model_details={"horizon_days": 1})
    for enabled in (True, False):
        monkeypatch.setenv("GOLD_SHADOW_COMPASS", str(int(enabled)))
        files = _write_report_outputs(tmp_path, "direct", daily.date.iloc[-1], daily.close.iloc[-1],
                                      daily, [row], None, None, None)
        pred = json.loads(Path(files["scenario_json"]).read_text())["predictions"][0]
        assert ("compass_direction" in pred) is enabled
        assert ("compass_direction" in pd.read_csv(files["scenario_csv"])) is enabled
        assert ("方向对照（实验" in Path(files["report_md"]).read_text()) is enabled
        assert {k: v for k, v in pred.items() if not k.startswith("compass_")} == row
        assert "compass_direction" not in row
