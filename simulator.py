#!/usr/bin/env python3
"""
simulator.py - virtual ESP32-S3 water-quality edge node(s) for ThingsBoard.

Run (no network, development):
    python simulator.py --dry-run --scenario demo
Run (live, TLS 8883, tokens read from .env):
    python simulator.py --scenario demo
Manual demo control (type a command + Enter while it runs):
    e [node] [severity]   contamination event      s/r [node]  supply cut / restore
    o / u                 outage start / end       h help      q quit

Pipeline per tick and per node:
    WaterNode.step(t) -> Reading -> log -> ground-truth CSV -> threshold tracker -> sink.submit()
"""
import argparse
import csv
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import config as C
import simlog
from scenario import ScenarioRunner, load_scenario
from sinks import ConsoleSink, MqttSink, Reading
from store_forward import FakeTransport, MqttTransport, SqliteStoreForwardSink
from water_model import PROFILES, WaterNode

BASE = Path(__file__).resolve().parent
sysl, datal = logging.getLogger("SYSTEM"), logging.getLogger("DATA")
statel, threshl = logging.getLogger("STATE"), logging.getLogger("THRESH")

KEYS = ["ph", "turbidity_ntu", "tds_ppm", "water_temp_c", "flow_lpm", "rssi_dbm"]


# --------------------------------------------------------------------------
class ThresholdTracker:
    """Ground-truth breach/clear log mirroring the ThingsBoard alarm hysteresis.
    Used later for the 'alarm activation delay' metric (breach ts vs alarm ts)."""

    def __init__(self, node_id, writer):
        self.node_id, self.w = node_id, writer
        self.active = {i: False for i in range(len(C.THRESHOLDS))}

    def update(self, r: Reading):
        for i, (key, op, trip, clear, label) in enumerate(C.THRESHOLDS):
            v = r.values[key]
            if op == ">":
                hit, ok = v > trip, v < clear
            elif op == "<":
                hit, ok = v < trip, v >= clear
            else:
                hit, ok = v == trip, v > trip
            if not self.active[i] and hit:
                self.active[i] = True
                self._emit("BREACH", label, key, v, r.ts_ms)
            elif self.active[i] and ok:
                self.active[i] = False
                self._emit("CLEAR", label, key, v, r.ts_ms)

    def _emit(self, kind, label, key, v, ts):
        threshl.warning("%s %-6s %s (%s=%s) ts_ms=%d", self.node_id, kind, label, key, v, ts)
        self.w.writerow([ts, self.node_id, label, kind, v])


# --------------------------------------------------------------------------
def keyboard_thread(runner: ScenarioRunner):
    help_txt = ("commands: e [n] [sev] event | s [n] supply cut | r [n] restore | "
                "o outage | u outage end | q quit   (n = node number, omit = all)")
    sysl.info(help_txt)

    def node_id(tok):
        return f"node-{tok}" if tok.isdigit() else None

    for line in sys.stdin:
        p = line.split()
        if not p:
            continue
        cmd, rest = p[0].lower(), p[1:]
        node = node_id(rest[0]) if rest and rest[0].isdigit() else None
        nums = [x for x in rest if x.replace(".", "", 1).isdigit()]
        if cmd == "e":
            sev = float(nums[-1]) if (len(nums) > 1 or (nums and node is None)) else 0.6
            runner.command("contamination", node or "node-1", severity=sev)
        elif cmd == "s":
            runner.command("supply_cut", node or "node-3")
        elif cmd == "r":
            runner.command("supply_restore", node)
        elif cmd == "o":
            runner.command("outage_start", node)
        elif cmd == "u":
            runner.command("outage_end", node)
        elif cmd == "q":
            runner.command("end")
            return
        else:
            sysl.info(help_txt)


def load_env():
    env = BASE / ".env"
    if env.exists():
        try:
            from dotenv import load_dotenv
            load_dotenv(env, encoding="utf-8-sig")   # utf-8-sig: tolerate a Notepad/PowerShell BOM
        except ImportError:                               # tiny fallback parser
            for ln in env.read_text(encoding="utf-8-sig").splitlines():
                if "=" in ln and not ln.strip().startswith("#"):
                    k, v = ln.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"\''))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", default="demo", help="name in scenarios/ or path to a JSON file")
    ap.add_argument("--profile", default="demo", choices=PROFILES, help="event time constants")
    ap.add_argument("--interval", type=float, default=2.0, help="seconds between readings")
    ap.add_argument("--seed", type=int, default=42, help="RNG seed -> repeatable runs")
    ap.add_argument("--start-hour", type=float, default=8.0, help="simulated clock-of-day at start")
    ap.add_argument("--diurnal-speedup", type=float, default=None,
                    help="x faster day/night cycle (default 360 for demo profile, 1 for realistic)")
    ap.add_argument("--dry-run", action="store_true", help="no MQTT, console sink only")
    ap.add_argument("--fast", action="store_true", help="virtual clock, no sleeping (implies --dry-run)")
    ap.add_argument("--duration", type=float, default=None, help="stop after N scenario seconds")
    ap.add_argument("--direct", action="store_true", help="live MQTT WITHOUT store-and-forward (baseline for comparison)")
    ap.add_argument("--buffer-max", type=int, default=C.BUFFER_MAX_ROWS, help="max rows in the SQLite buffer")
    ap.add_argument("--batch-size", type=int, default=C.BATCH_SIZE, help="rows per replay publish")
    ap.add_argument("--backoff-min", type=float, default=C.BACKOFF_MIN_S)
    ap.add_argument("--backoff-max", type=float, default=C.BACKOFF_MAX_S)
    ap.add_argument("--db-dir", default=str(BASE / "data"), help="where the SQLite buffers live")
    ap.add_argument("--persist", action="store_true", help="fixed DB file names so a restart replays leftovers")
    ap.add_argument("--no-tls", action="store_true", help="use port 1883 (development only)")
    ap.add_argument("--quiet-data", action="store_true", help="hide per-reading lines on screen")
    ap.add_argument("--no-keyboard", action="store_true")
    ap.add_argument("--out-dir", default=str(BASE / "logs"))
    a = ap.parse_args()
    a.dry_run = a.dry_run or a.fast
    speedup = a.diurnal_speedup if a.diurnal_speedup is not None else (360.0 if a.profile == "demo" else 1.0)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(a.out_dir)
    log_path = simlog.setup(out, run_id, quiet_data=a.quiet_data)
    load_env()

    scen_name, steps = load_scenario(a.scenario, BASE)
    profile = PROFILES[a.profile]
    sysl.info("=== Edge simulator start | scenario='%s' profile=%s interval=%.1fs seed=%d "
              "mode=%s ===", scen_name, a.profile, a.interval, a.seed,
              "DRY-RUN" if a.dry_run else "LIVE MQTT/TLS")

    nodes, sinks = {}, {}
    host = os.getenv("THINGSBOARD_HOST", "mqtt.eu.thingsboard.cloud")
    port = int(os.getenv("THINGSBOARD_PORT", "1883" if a.no_tls else "8883"))
    if not (a.dry_run or a.fast):
        sysl.info("MQTT target %s:%d tls=%s", host, port, not a.no_tls)
        if not a.no_tls and port == 1883:
            sysl.error("TLS requested but port is 1883 (plaintext). Set THINGSBOARD_PORT=8883.")
            sys.exit(2)
    for i, cfg in enumerate(C.NODES):
        nodes[cfg.node_id] = WaterNode(cfg, profile, seed=a.seed + i,
                                       start_hour=a.start_hour, diurnal_speedup=speedup)
        db_path = Path(a.db_dir) / (f"buffer_{cfg.node_id}.db" if a.persist else f"buffer_{run_id}_{cfg.node_id}.db")
        mk_sink = lambda tr: SqliteStoreForwardSink(cfg.node_id, db_path, tr, max_rows=a.buffer_max,
                                                    batch_size=a.batch_size, backoff_min=a.backoff_min,
                                                    backoff_max=a.backoff_max)
        if a.fast:
            sinks[cfg.node_id] = ConsoleSink(cfg.node_id)            # virtual clock: no threads/DB
        elif a.dry_run:
            Path(a.db_dir).mkdir(parents=True, exist_ok=True)
            sinks[cfg.node_id] = mk_sink(FakeTransport(cfg.node_id))  # full store-and-forward, fake broker
        else:
            tok = os.getenv(cfg.token_env)
            if not tok:
                sysl.error("missing %s - put it in .env (see .env.example)", cfg.token_env)
                sys.exit(2)
            if a.direct:
                sinks[cfg.node_id] = MqttSink(cfg.node_id, host, port, tok, use_tls=not a.no_tls)
            else:
                Path(a.db_dir).mkdir(parents=True, exist_ok=True)
                sinks[cfg.node_id] = mk_sink(MqttTransport(cfg.node_id, host, port, tok, use_tls=not a.no_tls,
                                                           backoff_min=a.backoff_min, backoff_max=a.backoff_max))
        sysl.info("%s '%s' lat=%.4f lon=%.4f", cfg.node_id, cfg.name, cfg.latitude, cfg.longitude)

    runner = ScenarioRunner(steps, nodes, sinks)
    if not a.fast and not a.no_keyboard and sys.stdin.isatty():
        threading.Thread(target=keyboard_thread, args=(runner,), daemon=True).start()

    # ground-truth files (for the manuscript metrics)
    gt_f = open(out / f"ground_truth_{run_id}.csv", "w", newline="")
    br_f = open(out / f"breaches_{run_id}.csv", "w", newline="")
    gt, br = csv.writer(gt_f), csv.writer(br_f)
    gt.writerow(["ts_ms", "node", "state"] + KEYS)
    br.writerow(["ts_ms", "node", "rule", "event", "value"])
    trackers = {n: ThresholdTracker(n, br) for n in nodes}
    last_state = {n: "NORMAL" for n in nodes}
    generated = {n: 0 for n in nodes}

    start_epoch = time.time()
    t0 = time.monotonic()
    k = 0
    try:
        while not runner.finished:
            t = k * a.interval if a.fast else time.monotonic() - t0
            if a.duration is not None and t > a.duration:
                sysl.info("duration %.0fs reached", a.duration)
                break
            runner.poll(t)
            if runner.finished:
                break
            ts_ms = int((start_epoch + t) * 1000) if a.fast else int(time.time() * 1000)
            for nid, node in nodes.items():
                vals = node.step(t, a.interval)
                r = Reading(nid, ts_ms, vals, node.state)
                generated[nid] += 1
                if node.state != last_state[nid]:
                    statel.warning("%s %s -> %s", nid, last_state[nid], node.state)
                    last_state[nid] = node.state
                datal.info("%s ph=%.2f turb=%.1f tds=%.0f temp=%.1f flow=%.1f rssi=%d [%s]", nid,
                           vals["ph"], vals["turbidity_ntu"], vals["tds_ppm"],
                           vals["water_temp_c"], vals["flow_lpm"], vals["rssi_dbm"], node.state)
                gt.writerow([ts_ms, nid, node.state] + [vals[x] for x in KEYS])
                trackers[nid].update(r)
                sinks[nid].submit(r)
            k += 1
            if not a.fast:                                # drift-free scheduling
                time.sleep(max(0.0, t0 + k * a.interval - time.monotonic()))
    except KeyboardInterrupt:
        sysl.info("interrupted by user")
    finally:
        for nid, snk in sinks.items():
            snk.close()                      # drains the buffer first if the link is up
        gt_f.close()
        br_f.close()
        sysl.info("=== stop | generated=%s | log=%s ===", generated, log_path.name)


if __name__ == "__main__":
    main()
