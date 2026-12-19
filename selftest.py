"""selftest.py - verifies the generator against the brief. Run: python selftest.py"""
import math, statistics as st
import config as C
from water_model import WaterNode, PROFILES

def run(seed=1, prof="demo", dur=300, dt=2.0, events=(), supply=(), node=0):
    n = WaterNode(C.NODES[node], PROFILES[prof], seed, start_hour=8, diurnal_speedup=360 if prof=="demo" else 1)
    out, t, ev, sp = [], 0.0, list(events), list(supply)
    while t <= dur:
        while ev and ev[0][0] <= t: n.trigger_event(t, ev.pop(0)[1])
        while sp and sp[0][0] <= t: n.set_supply(sp.pop(0)[1])
        out.append((t, n.step(t, dt), n.state)); t += dt
    return out

def check(name, ok):
    print(("PASS" if ok else "FAIL"), name); assert ok, name

# 1 baseline ranges (24 simulated hours, all nodes)
for i in range(3):
    r = run(seed=i, prof="demo", dur=240, node=i)
    r += run(seed=i+9, prof="realistic", dur=86400, dt=60, node=i)
    for k, (lo, hi) in {"ph": C.RANGES["ph"], "turbidity_ntu": C.RANGES["turb"], "tds_ppm": C.RANGES["tds"],
                        "water_temp_c": C.RANGES["temp"], "flow_lpm": C.RANGES["flow"]}.items():
        v = [x[1][k] for x in r]
        check(f"node-{i+1} baseline {k} in [{lo},{hi}] (min {min(v)}, max {max(v)})",
              lo <= min(v) and max(v) <= hi)

# 2 diurnal cycle: temperature has a day/night swing and is not constant
r = run(prof="realistic", dur=86400, dt=60)
T = [x[1]["water_temp_c"] for x in r]
check(f"diurnal swing >= 4 C (got {max(T)-min(T):.1f})", max(T) - min(T) >= 4)

# 3 event coupling
r = run(events=[(20, 0.6)], dur=260)
base = [x[1] for x in r if x[0] < 20]; ev = [x[1] for x in r if 20 <= x[0]]
b = lambda k: st.mean(d[k] for d in base)
pk = lambda k, f: f(d[k] for d in ev)
check(f"turbidity peak > 200 NTU ({pk('turbidity_ntu', max)})", pk("turbidity_ntu", max) > 200)
check(f"TDS rises > +250 ppm ({pk('tds_ppm', max)-b('tds_ppm'):.0f})", pk("tds_ppm", max) - b("tds_ppm") > 250)
pmin = pk("ph", min)
check(f"pH depressed below 6.5 but above floor ({pmin})", C.PH_FLOOR - .15 <= pmin < 6.5)
fl = [d["flow_lpm"] for d in ev[:12]]
check(f"flow perturbed by pressure transient (range {min(fl)}-{max(fl)} vs base {b('flow_lpm'):.1f})", (max(fl) - min(fl)) > 0.2 * b("flow_lpm"))
t_turb = max(r, key=lambda x: x[1]["turbidity_ntu"])[0]
t_tds = max(r, key=lambda x: x[1]["tds_ppm"])[0]
check(f"TDS lags turbidity (turb peak t={t_turb:.0f}s, TDS peak t={t_tds:.0f}s)", t_tds >= t_turb)
# rise time: baseline -> >50 NTU within the rise window, washout exponential
t50 = next(x[0] for x in r if x[1]["turbidity_ntu"] > 50)
check(f"fast rise: >50 NTU within {t50-20:.0f}s of trigger", t50 - 20 <= PROFILES["demo"].rise_s)
w = [(x[0], x[1]["turbidity_ntu"]) for x in r if 20 + 45 + 30 <= x[0] <= 20 + 45 + 120]
xs, ys = [a for a, _ in w], [math.log(max(v - 5, 1e-3)) for _, v in w]
mx, my = st.mean(xs), st.mean(ys)
slope = sum((a - mx) * (c - my) for a, c in zip(xs, ys)) / sum((a - mx) ** 2 for a in xs)
check(f"washout is exponential, tau ~ {-1/slope:.0f}s (target {PROFILES['demo'].tau_s})", abs(-1/slope - PROFILES['demo'].tau_s) < 12)
check("turbidity returns below 40 NTU (clear threshold)", r[-1][1]["turbidity_ntu"] < 40)

# 4 supply interruption
r = run(supply=[(20, False), (60, True)], dur=100)
z = [x[1]["flow_lpm"] for x in r if 28 <= x[0] <= 58]
check("flow exactly 0.0 during interruption", all(v == 0.0 for v in z))
check("flow recovers > 0 after restore", r[-1][1]["flow_lpm"] > 5)
check("no spurious zero before cut", all(x[1]["flow_lpm"] > 0 for x in r if x[0] < 20))

# 5 repeatability and formatting
a, b2 = run(seed=7, events=[(20, .6)]), run(seed=7, events=[(20, .6)])
check("same seed -> identical series", a == b2)
check("different seed -> different series", a != run(seed=8, events=[(20, .6)]))
d = a[10][1]
check("decimal places ph2/turb1/tds0/temp1/flow1", all(round(d[k], n) == d[k] for k, n in
      [("ph", 2), ("turbidity_ntu", 1), ("tds_ppm", 0), ("water_temp_c", 1), ("flow_lpm", 1)]))
print("\nALL CHECKS PASSED")
