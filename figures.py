"""figures.py <run_id> [--drain-run <run_id>] [--node node-1] [--out figures]

Manuscript figures built from the SQLite buffers (data/buffer_<run>_<node>.db):

  fig_latency_cdf_<run>.png   CDF of acquisition -> PUBACK latency, LIVE rows only (all nodes),
                              with median / P95 marked. Replayed rows are excluded because their
                              latency is the outage length, not the delivery path.
  fig_drain_<drain-run>_<node>.png
                              buffer depth reconstructed from the table itself:
                              depth(t) = rows acquired by t  -  rows acknowledged by t.
                              (The 'buffer_depth' payload field is only written at insert time,
                              so it cannot show the drain; this reconstruction can.)

Usage examples:
    python figures.py 20261127_185354 --drain-run 20261127_174139
    python figures.py 20261127_185354                      # drain curve from the same run
"""
import argparse
import glob
import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

BASE = Path(__file__).resolve().parent


def _rows(run, node=None):
    pat = f"buffer_{run}_{node or 'node-*'}.db"
    out = {}
    for db in sorted(glob.glob(str(BASE / "data" / pat))):
        c = sqlite3.connect(db)
        out[Path(db).stem.split("_")[-1]] = c.execute(
            "SELECT ts_ms, synced, synced_ms, replayed FROM readings ORDER BY ts_ms").fetchall()
        c.close()
    if not out:
        raise SystemExit(f"no buffer databases found for run {run} in {BASE / 'data'}")
    return out


def _clean(ax):
    ax.tick_params(labelsize=8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def latency_cdf(run, out_dir):
    lat = []
    for rows in _rows(run).values():
        lat += [r[2] - r[0] for r in rows if r[1] == 1 and not r[3]]
    lat.sort()
    n = len(lat)
    if n == 0:
        raise SystemExit(f"run {run}: no live synced rows - nothing to plot")
    y = [(i + 1) / n for i in range(n)]
    p = lambda q: lat[min(n - 1, int(round((n - 1) * q)))]
    fig, ax = plt.subplots(figsize=(6.0, 3.4))
    ax.step(lat, y, where="post", color="#0072B2", lw=1.4)
    for q, lab, col in ((0.5, "median", "#009E73"), (0.95, "P95", "#D55E00")):
        ax.axvline(p(q), color=col, lw=0.9, ls="--")
        ax.text(p(q), 0.04, f" {lab} {p(q):.0f} ms", rotation=90, fontsize=7, color=col, va="bottom")
    ax.set_xlabel("End-to-end latency, acquisition to broker acknowledgement (ms)", fontsize=8)
    ax.set_ylabel("Cumulative fraction of messages", fontsize=8)
    ax.set_title(f"Live-message latency CDF (n = {n}, 3 nodes)", fontsize=9)
    ax.set_ylim(0, 1.02)
    _clean(ax)
    fig.tight_layout()
    path = out_dir / f"fig_latency_cdf_{run}.png"
    fig.savefig(path, dpi=200)
    print("wrote", path)


def drain_curve(run, node, out_dir):
    rows = _rows(run, node)[node]
    t0 = rows[0][0]
    ev = [(r[0], +1) for r in rows] + [(r[2], -1) for r in rows if r[1] == 1 and r[2]]
    ev.sort()
    t, d, depth = [0.0], [0], 0
    for ts, delta in ev:
        t.append((ts - t0) / 1000.0)
        d.append(depth)             # hold previous value so the plot is a true step
        depth += delta
        t.append((ts - t0) / 1000.0)
        d.append(depth)
    peak = max(d)
    fig, ax = plt.subplots(figsize=(6.0, 3.4))
    ax.plot(t, d, color="#0072B2", lw=1.3)
    ax.fill_between(t, d, color="#0072B2", alpha=0.12, lw=0)
    ax.annotate(f"peak {peak} rows", (t[d.index(peak)], peak), xytext=(6, -2),
                textcoords="offset points", fontsize=7)
    ax.set_xlabel("Scenario time (s)", fontsize=8)
    ax.set_ylabel("Unsynced rows in SQLite buffer", fontsize=8)
    ax.set_title(f"{node}: buffer depth during outage and replay", fontsize=9)
    _clean(ax)
    fig.tight_layout()
    path = out_dir / f"fig_drain_{run}_{node}.png"
    fig.savefig(path, dpi=200)
    print("wrote", path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run_id")
    ap.add_argument("--drain-run", default=None, help="run to use for the drain curve (default: run_id)")
    ap.add_argument("--node", default="node-1")
    ap.add_argument("--out", default="figures")
    a = ap.parse_args()
    out = BASE / a.out
    out.mkdir(exist_ok=True)
    latency_cdf(a.run_id, out)
    drain_curve(a.drain_run or a.run_id, a.node, out)
