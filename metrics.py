"""metrics.py <run_id> - mandatory quantitative results from a run's SQLite buffers + logs.

  latency        synced_ms - ts_ms   (acquisition -> PUBACK). 'live' rows = delivered outside a replay;
                 replayed rows are reported separately (their latency is the outage length).
  delivery ratio rows confirmed synced / rows generated (ground_truth csv)
  flush rate / recovery time   parsed from the 'REPLAY complete' log lines
  data loss      generated - synced - still pending  (evictions show up here)
Data loss against ThingsBoard itself (rows present in the cloud) is measured by tb_verify.py.
"""
import csv, glob, json, re, sqlite3, statistics as st, sys
from pathlib import Path

BASE = Path(__file__).resolve().parent

def pct(v, p):
    v = sorted(v); k = (len(v) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)

def summ(v):
    return {"n": len(v), "mean": round(st.mean(v), 1), "median": round(st.median(v), 1),
            "p95": round(pct(v, 95), 1), "max": round(max(v), 1)} if v else {"n": 0}

def main(run_id):
    gt = BASE / "logs" / f"ground_truth_{run_id}.csv"
    log = BASE / "logs" / f"sim_{run_id}.log"
    gen = {}
    for r in csv.DictReader(open(gt)):
        gen[r["node"]] = gen.get(r["node"], 0) + 1
    out = {"run_id": run_id, "nodes": {}}
    live_all, rep_all = [], []
    for db in sorted(glob.glob(str(BASE / "data" / f"buffer_{run_id}_*.db"))):
        node = Path(db).stem.split("_")[-1]
        c = sqlite3.connect(db)
        rows = c.execute("SELECT ts_ms, synced, synced_ms, replayed FROM readings").fetchall()
        evicted = c.execute("SELECT value FROM buffer_stats WHERE key='evicted_total'").fetchone()[0]
        synced = [r for r in rows if r[1] == 1]
        live = [r[2] - r[0] for r in synced if not r[3]]
        rep = [r[2] - r[0] for r in synced if r[3]]
        live_all += live; rep_all += rep
        g = gen.get(node, 0); pending = sum(1 for r in rows if r[1] == 0)
        lost = g - len(synced) - pending
        out["nodes"][node] = {"generated": g, "synced": len(synced), "pending": pending, "evicted": evicted,
                              "delivery_ratio_pct": round(100 * len(synced) / g, 2) if g else None,
                              "data_loss_rows": lost, "data_loss_pct": round(100 * lost / g, 2) if g else None}
    out["latency_ms_live"] = summ(live_all)
    out["latency_ms_replayed"] = summ(rep_all)
    pat = re.compile(r"(node-\d) REPLAY complete \| rows=(\d+) secs=([\d.]+) rate=([\d.]+) rows/s recovery_s=([\d.]+) depth_before=(\d+)")
    out["replays"] = [{"node": m[1], "rows": int(m[2]), "secs": float(m[3]), "rows_per_s": float(m[4]),
                       "recovery_s": float(m[5]), "depth_before": int(m[6])}
                      for m in map(pat.search, open(log, encoding="utf-8")) if m]
    g = sum(v["generated"] for v in out["nodes"].values()); s_ = sum(v["synced"] for v in out["nodes"].values())
    out["total"] = {"generated": g, "synced": s_, "delivery_ratio_pct": round(100 * s_ / g, 2) if g else None}
    (BASE / "logs" / f"metrics_{run_id}.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))
    if out["latency_ms_live"]["n"] < 200:
        print(f"\nNOTE: only {out['latency_ms_live']['n']} live messages - the brief needs >= 200. Run longer.")

if __name__ == "__main__":
    main(sys.argv[1])
