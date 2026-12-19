"""Research only: walk-forward convex pooling against a no-change benchmark."""
from __future__ import annotations

import numpy as np
import pandas as pd

PRIOR = np.array([.475, .05, .475])
DIRECT = ["down_probability", "flat_probability", "up_probability"]
REVERSAL = ["challenger_down", "challenger_flat", "challenger_up"]


def weights(x, y, n):
    """Two expert deviations from the anchor; its weight is 1 - sum(w)."""
    if not n or not np.any(y):
        return np.zeros(2)
    # Penalize each coefficient by one session's mean squared benchmark loss.
    a = x.T @ x + np.eye(2) * (y @ y / n)
    b = x.T @ y
    w = np.linalg.solve(a, b)
    if min(w) >= 0 and w.sum() <= 1:
        return w
    # A constrained optimum outside the interior lies on one of three edges.
    t = np.clip((b[0] - b[1] + a[1, 1] - a[0, 1]) /
                (a[0, 0] + a[1, 1] - 2 * a[0, 1]), 0, 1)
    u, v = np.clip(b / a.diagonal(), 0, 1)
    return min(np.array([[u, 0], [0, v], [t, 1-t]]), key=lambda z: z @ a @ z - 2 * b @ z)


def walk_forward(paired):
    """Inputs are paired, verified, unique direct/reversal predictions."""
    rows = []
    for _, g in paired.groupby("horizon"):
        g = g.sort_values("target_date")
        origin = g.origin_date.to_numpy()
        target = g.target_date.to_numpy()
        base = g.origin_close.to_numpy()
        x = g[["pred_close", "challenger_close"]].to_numpy() - base[:, None]
        d = g.actual_delta.to_numpy()
        p = np.stack([g[DIRECT].to_numpy(float), g[REVERSAL].to_numpy(float)], axis=2)
        if not np.isfinite(p).all() or (p < 0).any() or not np.allclose(p.sum(axis=1), 1):
            raise ValueError("pool requires complete probability vectors")
        q = p - PRIOR[None, :, None]
        y = np.column_stack([d < -.5, abs(d) <= .5, d > .5]) - PRIOR
        for i, index in enumerate(g.index):
            # Work backwards from this origin, allowing shared endpoints only.
            end = origin[i]
            chosen = []
            for j in range(i - 1, -1, -1):
                if target[j] <= end:
                    chosen.append(j)
                    end = origin[j]
                    if len(chosen) == 60:
                        break
            n = len(chosen)
            w = weights(x[chosen], d[chosen], n)
            v = weights(q[chosen].reshape(-1, 2), y[chosen].ravel(), n)
            down, flat, up = PRIOR + q[i] @ v
            rows.append(dict(index=index, pool_n=n, pool_last=target[chosen[0]] if n else None,
                             price_direct=w[0], price_reversal=w[1], prob_direct=v[0], prob_reversal=v[1],
                             pool_close=round(base[i] + x[i] @ w, 2),
                             pool_down=down, pool_flat=flat, pool_up=up))
    return paired.join(pd.DataFrame(rows).set_index("index"))
