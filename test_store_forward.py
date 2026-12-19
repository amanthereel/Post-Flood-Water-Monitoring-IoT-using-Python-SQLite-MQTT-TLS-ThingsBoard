"""test_store_forward.py - verifies the SQLite store-and-forward contract with a fake broker.
Run: python test_store_forward.py"""
import json, sqlite3, tempfile, time
from pathlib import Path
from sinks import Reading
from store_forward import SqliteStoreForwardSink, FakeTransport

BASE = 1_795_000_000_000
def ok(name, cond): print(("PASS" if cond else "FAIL"), name); assert cond, name
def wait_for(cond, timeout=10):
    t = time.time() + timeout
    while time.time() < t:
        if cond(): return True
        time.sleep(0.02)
    return False
def mk(tmp, name="a", tr=None, **kw):
    tr = tr or FakeTransport(per_publish_s=0.005)
    kw.setdefault("backoff_min", 0.05); kw.setdefault("backoff_max", 0.2)
    return SqliteStoreForwardSink("node-1", Path(tmp) / f"{name}.db", tr, **kw), tr
def rd(i): return Reading("node-1", BASE + i * 1000, {"ph": 7.0 + i / 1000, "turbidity_ntu": 4.0})

with tempfile.TemporaryDirectory() as tmp:
    # 1 online path: durable first, marked synced after publish
    s, tr = mk(tmp, "t1")
    for i in range(10): s.submit(rd(i)); time.sleep(0.01)
    ok("online: all rows delivered and marked synced", wait_for(lambda: s.depth() == 0) and len(tr.received) == 10)
    ok("online: rows kept in DB with synced=1 and synced_ms set",
       s.db.execute("SELECT COUNT(*) FROM readings WHERE synced=1 AND synced_ms IS NOT NULL").fetchone()[0] == 10)
    s.close()

    # 2 outage: accumulate, no crash, replay chronological in batches, timestamps preserved
    s, tr = mk(tmp, "t2", batch_size=10)
    s.set_link(False); time.sleep(0.2)
    n0 = len(tr.received)
    t0 = time.time()
    for i in range(45): s.submit(rd(i))
    ok(f"outage: 45 submits never block ({time.time()-t0:.2f}s)", time.time() - t0 < 2)
    ok("outage: nothing published, 45 rows buffered", len(tr.received) == n0 and s.depth() == 45)
    depths = [json.loads(p)["buffer_depth"] for (p,) in s.db.execute("SELECT payload FROM readings ORDER BY ts_ms")]
    ok("outage: buffer_depth telemetry grows 1..45", depths == list(range(1, 46)))
    s.set_link(True)
    ok("replay: buffer fully drained after reconnect", wait_for(lambda: s.depth() == 0))
    got = [ts for _, ts, _ in tr.received]
    ok("replay: ORIGINAL timestamps preserved, chronological, none lost", got == [BASE + i * 1000 for i in range(45)])
    ok(f"replay: sent in batches <= 10 {tr.batches}", max(tr.batches) <= 10 and sum(tr.batches) == 45)
    ok("replay: data is historical (receive time >> acquisition ts is irrelevant; ts is client-stamped)",
       all(abs(rt - ts) > 0 for rt, ts, _ in tr.received))
    s.close()

    # 3 eviction: oldest-first; synced rows go before unsynced rows
    s, tr = mk(tmp, "t3", max_rows=20)
    s.set_link(False); time.sleep(0.2)
    for i in range(35): s.submit(rd(i))
    rows = [ts for (ts,) in s.db.execute("SELECT ts_ms FROM readings ORDER BY ts_ms")]
    ok("evict: capacity respected (20 rows)", len(rows) == 20)
    ok("evict: OLDEST dropped, newest kept", rows[0] == BASE + 15 * 1000 and rows[-1] == BASE + 34 * 1000)
    ok("evict: evicted_total == 15", s.stats()["evicted"] == 15)
    s.close(drain=False)
    s, tr = mk(tmp, "t3b", max_rows=12)
    for i in range(10): s.submit(rd(i)); time.sleep(0.01)
    wait_for(lambda: s.depth() == 0)
    s.set_link(False); time.sleep(0.2)
    for i in range(10, 18): s.submit(rd(i))
    ok("evict: synced rows dropped first -> zero data loss", s.stats()["evicted"] == 0 and s.depth() == 8)
    s.close(drain=False)

    # 4 power loss / restart: unsynced rows survive and are replayed
    s, tr = mk(tmp, "t4")
    s.set_link(False); time.sleep(0.2)
    for i in range(15): s.submit(rd(i))
    s.close(drain=False)                                  # "crash": no drain
    s2, tr2 = mk(tmp, "t4")                               # same DB file, new process
    ok("restart: 15 unsynced rows recovered and replayed",
       wait_for(lambda: s2.depth() == 0) and [t for _, t, _ in tr2.received] == [BASE + i * 1000 for i in range(15)])
    s2.close()

    # 5 unconfirmed publish: rows stay buffered and are retried (at-least-once)
    s, tr = mk(tmp, "t5")
    tr.fail_next = 3
    for i in range(5): s.submit(rd(i))
    ok("retry: nothing lost after 3 failed publishes",
       wait_for(lambda: s.depth() == 0) and sorted({t for _, t, _ in tr.received}) == [BASE + i * 1000 for i in range(5)])
    s.close()

    # 6 database really is WAL + FULL sync
    s, tr = mk(tmp, "t6")
    ok("sqlite journal_mode = wal", s.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
    ok("sqlite synchronous = FULL(2)", s.db.execute("PRAGMA synchronous").fetchone()[0] == 2)
    s.close()
print("\nALL STORE-AND-FORWARD CHECKS PASSED")
