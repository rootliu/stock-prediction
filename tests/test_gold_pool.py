import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from evaluate_gold_reversal import evaluate, gold_pool


@pytest.fixture
def sample():
    daily = pd.DataFrame(dict(date=pd.bdate_range("2024-01-01", periods=570),
                              close=600. + np.arange(570)))
    rows = []
    for i in range(558, 568):
        c = daily.close[i]
        rows.append(dict(origin_date=daily.date[i], target_date=daily.date[i + 2], horizon=2,
                         origin_close=c, actual_close=c + 2, actual_delta=2., pred_close=c + 1,
                         direction_signal="watch", down_probability=.25,
                         flat_probability=.05, up_probability=.70))
    return daily, pd.DataFrame(rows)


def test_mature_nonoverlapping_history_only_and_separate_scoring(sample):
    daily, records = sample
    full, _ = evaluate(daily, records, pool=True)
    assert full.pool_n.tolist() == [0, 0, 1, 1, 2, 2, 3, 3, 4, 4]
    assert (full.pool_last.iloc[2:] == full.origin_date.iloc[2:]).all()
    assert (full.pool_close.iloc[:2] == full.origin_close.iloc[:2]).all()
    part, scores = evaluate(daily, records.iloc[6:], prior=records.iloc[:6], pool=True)
    assert (scores.n == 4).all()
    pd.testing.assert_frame_equal(part, full.iloc[6:])
    assert np.allclose(part[["pool_up", "pool_flat", "pool_down"]].sum(axis=1), 1)


def test_later_outcomes_cannot_change_an_earlier_forecast(sample):
    daily, records = sample
    original, _ = evaluate(daily, records, pool=True)
    end = original.origin_date[6]
    daily.loc[daily.date > end, "close"] -= 100
    records["actual_close"] = daily.close.iloc[-10:].to_numpy()
    records["origin_close"] = daily.close.iloc[-12:-2].to_numpy()
    records["actual_delta"] = records.actual_close - records.origin_close
    changed, _ = evaluate(daily, records, pool=True)
    cols = original.filter(regex="^(pool_|prob_|price_)").columns
    pd.testing.assert_frame_equal(original.loc[:6, cols], changed.loc[:6, cols])
    assert original.price_direct[7] != changed.price_direct[7]


@pytest.mark.parametrize("case", ["duplicate", "wrong_date", "wrong_price", "nan_prob", "late_history"])
def test_bad_inputs_fail_closed(sample, case):
    daily, records = sample
    prior = None
    if case == "duplicate":
        records = pd.concat([records, records.iloc[:1]])
    elif case == "wrong_date":
        records.loc[0, "origin_date"] = daily.date[557]
    elif case == "wrong_price":
        records.loc[0, "actual_close"] += 1
    elif case == "nan_prob":
        records.loc[0, "up_probability"] = np.nan
    else:
        prior = records.tail(1)
    with pytest.raises(ValueError):
        evaluate(daily, records, pool=True, prior=prior)


def test_pool_projects_onto_simplex_edges():
    x = np.array([[1., 1.]] * 10)
    y = np.ones(10) * 2
    assert np.allclose(gold_pool.weights(x, y, 10), [.5, .5])
    x[:, 1] = -1.
    assert np.allclose(gold_pool.weights(x, y, 10), [1., 0.])
    assert np.allclose(gold_pool.weights(x, -y, 10), [0., 1.])
    assert np.allclose(gold_pool.weights(x, y * 0, 10), [0., 0.])
