#!/usr/bin/env python3
"""tb_verify.py <run_id> - measures against ThingsBoard itself (needs TB_URL/TB_USERNAME/TB_PASSWORD):

  DATA LOSS         rows generated (ground_truth csv) vs points actually stored in ThingsBoard
  ALARM DELAY       breach ts (breaches csv, ground truth) vs alarm createdTime in ThingsBoard
Use LIVE breaches for the 'alarm activation delay' metric (breaches that happened while the link was up);
breaches inside an outage are delayed by the outage itself - they are reported separately.
"""
import csv, os, sys, statistics as st, urllib.parse
from pathlib import Path
from tb_provision import TB
BASE = Path(__file__).resolve().parent

RULE_TO_TYPE = {"High Turbidity (Warning)": "High Turbidity", "Gross Contamination (Critical)": "Gross Contamination",
                "High TDS (Critical)": "High TDS", "pH Low (Critical)": "pH Out of Range",
                "Supply Interruption (Major)": "Supply Interruption"}

def main(run):
    tb = TB(os.environ["TB_URL"]); tb.login(os.environ["TB_USERNAME"], os.environ["TB_PASSWORD"])
    gt = list(csv.DictReader(open(BASE / "logs" / f"ground_truth_{run}.csv")))
    br = list(csv.DictReader(open(BASE / "logs" / f"breaches_{run}.csv")))
    t_lo, t_hi = int(gt[0]["ts_ms"]) - 1000, int(gt[-1]["ts_ms"]) + 1000
    delays, late = [], []
    for node in sorted({r["node"] for r in gt}):
        dev = tb.call("GET", f"/api/tenant/devices?deviceName={node}")["id"]
        did = dev["id"]
        q = urllib.parse.urlencode({"keys": "ph", "startTs": t_lo, "endTs": t_hi, "limit": 100000,
                                    "agg": "NONE", "useStrictDataTypes": "true"})
        pts = tb.call("GET", f"/api/plugins/telemetry/DEVICE/{did}/values/timeseries?{q}").get("ph", [])
        g = sum(1 for r in gt if r["node"] == node)
        got = len({p["ts"] for p in pts})
        print(f"{node}: generated={g} in_thingsboard={got} lost={g-got} ({100*(g-got)/g:.2f}%)")
        al = tb.call("GET", f"/api/alarm/DEVICE/{did}?pageSize=200&page=0&sortProperty=createdTime&sortOrder=ASC"
                            f"&startTime={t_lo}")["data"]
        for b in (x for x in br if x["node"] == node and x["event"] == "BREACH"):
            typ, ts = RULE_TO_TYPE.get(b["rule"]), int(b["ts_ms"])
            match = next((a for a in al if a["type"] == typ and a["createdTime"] >= ts - 1000), None)
            if match:
                d = match["createdTime"] - ts
                (delays if d < 10_000 else late).append((node, typ, d))
    print("\nALARM ACTIVATION DELAY (live breaches, ms):", [d for *_, d in delays])
    if delays:
        v = [d for *_, d in delays]
        print(f"  n={len(v)} mean={st.mean(v):.0f} ms median={st.median(v):.0f} max={max(v)}"
              + ("   <-- brief needs >= 10 events" if len(v) < 10 else ""))
    if late:
        print("breaches delayed by outage/replay (excluded):", late)

if __name__ == "__main__":
    main(sys.argv[1])
