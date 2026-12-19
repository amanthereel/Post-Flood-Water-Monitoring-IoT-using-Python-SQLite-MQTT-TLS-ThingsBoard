"""plot_run.py <ground_truth.csv> <node-id> <out.png> - small-multiples figure for the manuscript."""
import csv, sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

path, node, out = sys.argv[1:4]
rows = [r for r in csv.DictReader(open(path)) if r["node"] == node]
t0 = int(rows[0]["ts_ms"])
t = [(int(r["ts_ms"]) - t0) / 1000 for r in rows]
panels = [("turbidity_ntu", "Turbidity (NTU)", "#D55E00", [(50, "50 Warning"), (200, "200 Critical")]),
          ("tds_ppm", "TDS (ppm)", "#0072B2", [(500, "500 Critical")]),
          ("ph", "pH", "#009E73", [(6.5, "6.5 Critical")]),
          ("flow_lpm", "Flow (L/min)", "#CC79A7", []),
          ("water_temp_c", "Water temp (C)", "#E69F00", [])]
fig, ax = plt.subplots(len(panels), 1, figsize=(7.2, 7.6), sharex=True)
for a, (k, lab, col, th) in zip(ax, panels):
    a.plot(t, [float(r[k]) for r in rows], color=col, lw=1.2)
    for v, txt in th:
        a.axhline(v, color="#888", lw=.7, ls="--"); a.text(t[-1], v, txt + " ", va="bottom", ha="right", fontsize=7, color="#555")
    a.axvspan(60, 130, color="#999", alpha=.15, lw=0)
    a.set_ylabel(lab, fontsize=8); a.tick_params(labelsize=8)
    for s in ("top", "right"): a.spines[s].set_visible(False)
ax[0].text(95, ax[0].get_ylim()[1] * .62, "network outage (buffered)", ha="center", fontsize=7, color="#444")
ax[0].set_title(f"{node}: simulated contamination event (trigger t=20 s), severity 0.6", fontsize=9)
ax[-1].set_xlabel("Scenario time (s)", fontsize=8)
fig.tight_layout(); fig.savefig(out, dpi=200)
