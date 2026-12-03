"""Compare frozen direct forecasts with a causal conditional-return challenger."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml-service"))
from models.gold_reversal import estimate, history


def evaluate(shfe, records):
    rows = []
    for origin, group in records.groupby("origin_date"):
        hist = history(shfe, origin)
        closes = hist[0]
        for row in group.to_dict("records"):
            if not np.isclose(closes[-1], row["origin_close"], atol=0.005, rtol=0):
                raise ValueError(f"origin close mismatch: {origin}")
            rows.append(dict(row, **estimate(hist, row["horizon"]),
                             momentum=np.sign(closes[-1] - closes[-4])))
    frame = pd.DataFrame(rows)
    out = []
    for label, g in [("1-3", frame[frame.horizon <= 3]), ("5-10", frame[frame.horizon >= 5]),
                     ("down_shock", frame[frame.challenger_state == "down_shock"])] + [
                         (str(h), g) for h, g in frame.groupby("horizon")]:
        if g.empty:
            continue
        d = g.actual_delta.to_numpy()
        truth = np.column_stack([d < -0.5, abs(d) <= 0.5, d > 0.5])
        for name, point, cols in [
            ("direct", g.pred_close, ["down_probability", "flat_probability", "up_probability"]),
            ("challenger", g.challenger_close, ["challenger_down", "challenger_flat", "challenger_up"]),
            ("unchanged", g.origin_close, None)]:
            signals = (g.direction_signal if name == "direct" else g.challenger_signal)
            rec = dict(group=label, model=name, n=len(g), targets=g.target_date.nunique(),
                       mae=(g.actual_close-point).abs().mean(),
                       mape=(100*(g.actual_close-point).abs()/g.actual_close).mean(),
                       sign_hits=(np.sign(point-g.origin_close) == np.sign(d)).sum(),
                       momentum_hits=(g.momentum == np.sign(d)).sum())
            if cols:
                p = g[cols].to_numpy(float)
                valid = np.isfinite(p).all(axis=1)
                if (p[valid] < 0).any() or not np.allclose(p[valid].sum(axis=1), 1):
                    raise ValueError("invalid probability vector")
                rec.update(brier_n=valid.sum(), watch=(signals == "watch").sum())
                if valid.any():
                    prior = np.array([.475, .05, .475])
                    score = lambda q: np.square(q - truth[valid]).sum(axis=1).mean()
                    rec.update(brier=score(p[valid]), prior_brier=score(prior),
                               half_shrink_brier=score(.5 * (p[valid] + prior)))
            out.append(rec)
    return frame, pd.DataFrame(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("shfe", "records", "out"):
        parser.add_argument("--"+key, required=True, type=Path)
    args = parser.parse_args()
    rows, metrics = evaluate(pd.read_csv(args.shfe), pd.read_csv(args.records))
    args.out.mkdir(exist_ok=True, parents=True)
    rows.to_csv(args.out / "paired.csv", index=False)
    metrics.to_csv(args.out / "metrics.csv", index=False, float_format="%.6f")
    print(metrics.head(9).to_string(index=False))
