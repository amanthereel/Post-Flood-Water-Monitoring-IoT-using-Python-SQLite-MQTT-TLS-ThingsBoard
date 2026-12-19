"""plot_resilience.py <run_id> <node-id> <out.png> - buffer depth over time + latency (manuscript 8.3)."""
import glob, json, sqlite3, sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from pathlib import Path
run, node, out = sys.argv[1:4]
BASE = Path(__file__).resolve().parent
db = glob.glob(str(BASE / "data" / f"buffer_{run}_{node}.db"))[0]
rows = sqlite3.connect(db).execute("SELECT ts_ms, payload, synced_ms FROM readings ORDER BY ts_ms").fetchall()
t0 = rows[0][0]
t = [(r[0] - t0) / 1000 for r in rows]
depth = [json.loads(r[1])["buffer_depth"] for r in rows]
lat = [(r[2] - r[0]) / 1000 if r[2] else None for r in rows]
fig, (a, b) = plt.subplots(2, 1, figsize=(7.2, 4.8), sharex=True)
a.step(t, depth, where="post", color="#0072B2", lw=1.3); a.set_ylabel("Buffer depth (rows)", fontsize=8)
a.set_title(f"{node}: store-and-forward during outage (outage = depth rising, replay = drop to 0)", fontsize=9)
b.scatter([x for x, y in zip(t, lat) if y is not None], [y for y in lat if y is not None], s=6, color="#D55E00")
b.set_ylabel("Acquisition-to-ack latency (s)", fontsize=8); b.set_xlabel("Scenario time (s)", fontsize=8)
for ax in (a, b):
    ax.tick_params(labelsize=8)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
fig.tight_layout(); fig.savefig(out, dpi=200)
