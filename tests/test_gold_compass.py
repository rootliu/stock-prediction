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
    monkeypatch.delenv("GOLD_SHADOW_COMPASS_V2", raising=False)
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
    guarded = model.guarded(before, daily.close[400])
    assert model.annotate(daily, origin, [row]) == [dict(row, **before, **guarded)]
    monkeypatch.setenv("GOLD_SHADOW_COMPASS_V2", "0")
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
    guard = model.guarded(a, daily.close[90])
    assert guard["compass_v2_direction"] == "undecided" and guard["compass_v2_neutral"]
    assert guard["compass_v2_confidence"] is None
    assert guard["compass_v2_close"] == daily.close[90]


def test_copy_on_write_history(daily):
    with pd.option_context("mode.copy_on_write", True):
        history = model.prepare(daily)
    assert not history.side[:model.TREND].any()
    assert history.side.flags.writeable


@pytest.mark.parametrize("side", [-1, 1])
@pytest.mark.parametrize("support", [.3, .45, .6])
def test_guard_preserves_rule_and_flat_mass(side, support):
    down, up = (support, .9 - support) if side < 0 else (.9 - support, support)
    base = dict(compass_rule=side, compass_down=down, compass_up=up, compass_flat=.1,
                compass_close=1000 + np.sign(up - down), compass_conflict=support < .45)
    result = model.guarded(base, 1000.)
    assert result["compass_v2_direction"] == ("up" if side > 0 else "down")
    assert result["compass_v2_signal"] == "watch"
    assert result["compass_v2_flat"] == .1
    assert result["compass_v2_up"] + result["compass_v2_down"] == pytest.approx(.9)
    assert result["compass_v2_neutral"] is (support <= .45)
    assert result["compass_v2_confidence"] == max(45., support * 100)
    assert result["compass_v2_close"] == (1000 if support <= .45 else base["compass_close"])


def test_offline_guard_matches_live_and_expiry_is_causal(daily, monkeypatch):
    monkeypatch.setenv("GOLD_SHADOW_COMPASS", "1")
    monkeypatch.setenv("GOLD_SHADOW_COMPASS_V2", "1")
    daily.loc[390:, "close"] += 100
    origin = daily.date[395]
    live = model.annotate(daily, origin, [dict(model_details={"horizon_days": 10})])[0]
    rows = pd.DataFrame([dict(origin_date=origin, horizon=10, origin_close=daily.close[395],
                              **model.estimate(model.prepare(daily), origin, 10))])
    guarded = ev.add_guards(daily, rows)
    for key, value in live.items():
        if key.startswith("compass_v2_"):
            assert guarded.at[0, key] == value
    assert guarded.at[0, "compass_v2_direction"] == "down"
    assert guarded.at[0, "expiry_direction"] == "up"
    daily.loc[daily.date > origin, "close"] = 100.
    pd.testing.assert_frame_equal(guarded, ev.add_guards(daily, rows))
    with pytest.raises(ValueError, match="lifetime"):
        model.prepare(daily, shock_sessions=0)


def test_reliability_uses_declared_side_and_unrounded_bands():
    p = np.array([.4999, .5, .55, .6, .7, .45])
    data = pd.DataFrame(dict(
        target_date=pd.bdate_range("2026-01-02", periods=len(p)), horizon=2,
        origin_close=100., actual_close=101., actual_delta=1., compass_close=100.,
        compass_down=.9 - p, compass_up=p, compass_flat=.1,
        compass_v2_direction=["up"] * 5 + ["undecided"], compass_v2_close=100.,
        compass_v2_up=p, compass_v2_down=.9 - p, compass_v2_flat=.1))
    groups = ev.reliability(data)
    tiers = groups[(groups.model == "compass_v2") & (groups.horizon == "1-3")]
    assert tiers.tier.tolist() == ["<50", "50-55", "55-60", "60-70", "70+"]
    assert tiers.n.tolist() == tiers.hits.tolist() == [1] * 5
    scores = ev.score(data, *list(ev.models(data))[-1])
    assert scores["direction_hits"] == 5 and scores["sign_hits"] == 0
    assert scores["direction_accuracy"] == pytest.approx(5 / 6)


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
    for enabled, v2 in ((True, True), (True, False), (False, True)):
        monkeypatch.setenv("GOLD_SHADOW_COMPASS", str(int(enabled)))
        monkeypatch.setenv("GOLD_SHADOW_COMPASS_V2", str(int(v2)))
        files = _write_report_outputs(tmp_path, "direct", daily.date.iloc[-1], daily.close.iloc[-1],
                                      daily, [row], None, None, None)
        pred = json.loads(Path(files["scenario_json"]).read_text())["predictions"][0]
        assert ("compass_direction" in pred) is enabled
        csv = pd.read_csv(files["scenario_csv"])
        md = Path(files["report_md"]).read_text()
        assert ("compass_direction" in csv) is enabled
        assert ("方向对照（实验" in md) is enabled
        assert ("compass_v2_direction" in pred) is (enabled and v2)
        assert ("compass_v2_direction" in csv) is (enabled and v2)
        assert ("方向与信心分离" in md) is (enabled and v2)
        assert {k: v for k, v in pred.items() if not k.startswith("compass_")} == row
        assert "compass_direction" not in row
