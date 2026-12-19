"""
store_forward.py - SQLite store-and-forward sink (Member 2).

Contract (from the brief):
  1. EVERY reading is written to SQLite first (durable, fsync) - the DB is the source of truth.
  2. A background flusher publishes the oldest unsynced rows in batches (QoS 1) and marks rows
     synced ONLY after the PUBACK is confirmed.
  3. During an outage submit() never blocks, crashes or loses data: it just keeps inserting.
  4. On reconnection rows are replayed oldest-first, in batches, with the ORIGINAL acquisition
     timestamp (client-stamped ThingsBoard payload  [{"ts": <epoch ms>, "values": {...}}, ...]).
  5. Capacity: at most `max_rows` rows. Policy = EVICT OLDEST-FIRST (ring buffer), already-synced
     rows are dropped before any unsynced row is sacrificed. Every eviction is logged and counted.
  6. Console logs show state transitions: ONLINE <-> OFFLINE, BUFFERED, REPLAY start/batch/complete.

Delivery semantics are at-least-once. A batch that was sent but whose PUBACK was lost is sent again;
ThingsBoard overwrites a point with the same (device, key, ts), so duplicates are harmless.
"""
import json
import os
import logging
import random
import sqlite3
import threading
import time
from pathlib import Path

from sinks import Sink, Reading

log = logging.getLogger("LINK")
bufl = logging.getLogger("BUFFER")
repl = logging.getLogger("REPLAY")

SCHEMA = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
TOPIC = "v1/devices/me/telemetry"
REPLAY_MIN_BACKLOG = 3     # backlog larger than this is logged as a "replay", else it is just live traffic


# ===========================================================================
# Transports
# ===========================================================================
class FakeTransport:
    """In-process 'broker' for development/tests. Models per-publish overhead so batching matters."""

    def __init__(self, name="fake", per_publish_s=0.02, per_row_s=0.0005):
        self.name, self.per_publish_s, self.per_row_s = name, per_publish_s, per_row_s
        self.connected, self.deliberate_down = True, False
        self.received = []        # (receive_ms, ts_ms, values)
        self.batches = []         # batch sizes, in order
        self.fail_next = 0        # make the next N publishes fail (simulates lost PUBACK)

    @property
    def needs_manual_reconnect(self):
        return self.deliberate_down

    def publish_batch(self, batch, timeout):
        if not self.connected:
            return False
        if self.fail_next > 0:
            self.fail_next -= 1
            return False
        time.sleep(self.per_publish_s + self.per_row_s * len(batch))
        now = int(time.time() * 1000)
        self.batches.append(len(batch))
        self.received.extend((now, b["ts"], b["values"]) for b in batch)
        return True

    def disconnect(self):
        self.connected, self.deliberate_down = False, True

    def reconnect(self):
        self.connected, self.deliberate_down = True, False
        return True

    def close(self):
        pass


class MqttTransport:
    """paho-mqtt transport for ThingsBoard (token as username; TLS on 8883). Distinguishes
    AUTH failures (bad token - retrying will not help) from NETWORK failures in the logs."""

    def __init__(self, node_id, host, port, token, use_tls=True, ca_certs=None,
                 backoff_min=1, backoff_max=30):
        import paho.mqtt.client as mqtt           # lazy: dry-run needs no paho
        self.node_id, self.use_tls = node_id, use_tls
        self.connected, self.deliberate_down = False, False
        self._ev = threading.Event()
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sim-{node_id}-{os.getpid()}")   # unique per process: a stale run can no longer kick this one
        c.username_pw_set(token)                  # password left empty
        if use_tls:
            c.tls_set(ca_certs=ca_certs)          # system CA store; pass ca_certs for a private CA
        c.reconnect_delay_set(min_delay=backoff_min, max_delay=backoff_max)  # paho: exponential doubling
        c.max_inflight_messages_set(20)
        c.on_connect, c.on_disconnect, c.on_connect_fail = self._on_connect, self._on_disconnect, self._on_fail
        self.c = c
        c.connect_async(host, port, keepalive=60)
        c.loop_start()

    @property
    def needs_manual_reconnect(self):
        return self.deliberate_down

    def _on_connect(self, client, userdata, flags, rc, props=None):
        if rc.is_failure:
            txt = str(rc)
            if any(w in txt.lower() for w in ("password", "authorized", "credentials")):
                log.error("%s AUTH FAILURE (%s) - check the access token; retrying will not help",
                          self.node_id, txt)
            else:
                log.error("%s connect refused by broker (%s)", self.node_id, txt)
        else:
            self.connected = True
            log.info("%s MQTT connected (%s)", self.node_id, "TLS" if self.use_tls else "plaintext")
        self._ev.set()

    def _on_disconnect(self, client, userdata, flags, rc, props=None):
        self.connected = False
        if self.deliberate_down:
            log.info("%s MQTT disconnected (simulated outage)", self.node_id)
        else:
            log.warning("%s NETWORK FAILURE - connection lost (%s); paho will retry with backoff",
                        self.node_id, rc)

    def _on_fail(self, client, userdata):
        log.warning("%s NETWORK FAILURE - cannot reach broker; retrying with backoff", self.node_id)

    def publish_batch(self, batch, timeout):
        if not self.connected:
            return False
        try:
            info = self.c.publish(TOPIC, json.dumps(batch), qos=1)
            info.wait_for_publish(timeout=timeout)      # block until PUBACK
            return info.is_published()
        except (ValueError, RuntimeError) as e:
            log.warning("%s publish error: %s", self.node_id, e)
            return False

    def disconnect(self):
        """Deliberate (simulated) outage."""
        self.deliberate_down = True
        self.c.disconnect()
        self.c.loop_stop()      # paho's network thread ends after disconnect(); stop it cleanly so it can restart
        self.connected = False  # do not rely on the callback: loop_stop() may end the thread before it fires
        log.info("%s MQTT disconnected (simulated outage)", self.node_id)

    def reconnect(self):
        self._ev.clear()
        try:
            self.deliberate_down = False
            self.c.reconnect()
            self.c.loop_start()     # restart the network thread so the broker's CONNACK is processed
        except OSError as e:                              # DNS / TCP failure => network, not auth
            log.warning("%s NETWORK FAILURE on reconnect: %s", self.node_id, e)
            self.deliberate_down = True
            return False
        self._ev.wait(timeout=8)
        if not self.connected:
            self.deliberate_down = True                   # let our own backoff drive the next attempt
        return self.connected

    def close(self):
        try:
            self.c.disconnect()
        except Exception:                                 # noqa: BLE001
            pass
        self.c.loop_stop()


# ===========================================================================
# The sink
# ===========================================================================
class SqliteStoreForwardSink(Sink):
    def __init__(self, node_id, db_path, transport, max_rows=5000, batch_size=50,
                 backoff_min=1.0, backoff_max=30.0, publish_timeout=10.0):
        self.node_id, self.transport = node_id, transport
        self.max_rows, self.batch_size = max_rows, batch_size
        self.backoff_min, self.backoff_max = backoff_min, backoff_max
        self.publish_timeout = publish_timeout
        self.db_path = str(db_path)

        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None,
                                  timeout=5.0)
        self.db.executescript(SCHEMA)

        self.link_enabled = True
        self._state = None                  # "ONLINE" | "OFFLINE"
        self._restored_at = None            # monotonic time connectivity was restored (recovery-time metric)
        self._pub_backoff = backoff_min
        self._next_reconnect, self._rc_backoff = 0.0, backoff_min
        self.generated = 0
        self.wake, self.stop_evt = threading.Event(), threading.Event()

        left = self.depth()
        if left:
            log.warning("%s recovered %d unsynced rows from a previous run (power loss / restart) - "
                        "they will be replayed", node_id, left)
        self.thread = threading.Thread(target=self._run, name=f"flush-{node_id}", daemon=True)
        self.thread.start()

    # ---- helpers -----------------------------------------------------------
    def _count(self, where=""):
        with self.lock:
            return self.db.execute(f"SELECT COUNT(*) FROM readings {where}").fetchone()[0]

    def depth(self):
        return self._count("WHERE synced = 0")

    def total(self):
        return self._count()

    def _online(self):
        return self.link_enabled and self.transport.connected

    # ---- Sink API ----------------------------------------------------------
    def submit(self, r: Reading):
        """Called from the main loop. Durable insert FIRST; never touches the network."""
        with self.lock:
            depth = self.depth() + 1
            values = dict(r.values, buffer_depth=depth)
            self.db.execute("INSERT INTO readings (node_id, ts_ms, payload) VALUES (?,?,?)",
                            (r.node_id, r.ts_ms, json.dumps(values)))
            self.generated += 1
            self._enforce_capacity()
        if not self._online():
            bufl.info("%s BUFFERED ts=%d depth=%d/%d rows (db=%s)", self.node_id, r.ts_ms,
                      self.depth(), self.max_rows, Path(self.db_path).name)
        self.wake.set()

    def set_link(self, up: bool):
        """Scenario-driven outage toggle (simulated cellular outage)."""
        if up == self.link_enabled:
            return
        self.link_enabled = up
        if not up:
            self.transport.disconnect()
        else:
            self._restored_at = time.monotonic()      # recovery clock: connectivity restored NOW
            self._rc_backoff, self._next_reconnect = self.backoff_min, 0.0   # try at once
        self.wake.set()

    def close(self, drain=True, drain_timeout=15.0):
        if drain:
            t_end = time.monotonic() + drain_timeout
            while self.depth() and self._online() and time.monotonic() < t_end:
                self.wake.set()
                time.sleep(0.1)
        self.stop_evt.set()
        self.wake.set()
        self.thread.join(timeout=5)
        self.transport.close()
        pending = self.depth()
        log.info("%s sink closed | %s", self.node_id, self.stats())
        with self.lock:
            self.db.close()
        return pending

    def stats(self):
        with self.lock:
            ev = self.db.execute("SELECT value FROM buffer_stats WHERE key='evicted_total'").fetchone()[0]
        return {"generated": self.generated, "synced": self.total() - self.depth(),
                "pending": self.depth(), "evicted": ev}

    # ---- capacity / eviction ----------------------------------------------
    def _enforce_capacity(self):
        """Ring buffer: when full, drop already-synced rows first (free), then the OLDEST unsynced.

        Why oldest-first for this application: the newest readings describe the hazard NOW, which is
        what a duty officer must act on once the link returns, and the 14-day buffer sizing in the
        Task 2 design is a ring. Dropping NEW readings would freeze the picture at the start of
        the outage and hide the present state. The cost (oldest history lost) is logged loudly."""
        over = self.total() - self.max_rows
        if over <= 0:
            return
        self.db.execute("BEGIN")
        cur = self.db.execute("DELETE FROM readings WHERE id IN "
                              "(SELECT id FROM readings WHERE synced=1 ORDER BY ts_ms LIMIT ?)", (over,))
        over -= cur.rowcount
        if over > 0:
            lo, hi, n = self.db.execute(
                "SELECT MIN(ts_ms), MAX(ts_ms), COUNT(*) FROM "
                "(SELECT ts_ms FROM readings WHERE synced=0 ORDER BY ts_ms LIMIT ?)", (over,)).fetchone()
            self.db.execute("DELETE FROM readings WHERE id IN "
                            "(SELECT id FROM readings WHERE synced=0 ORDER BY ts_ms LIMIT ?)", (over,))
            self.db.execute("UPDATE buffer_stats SET value = value + ? WHERE key='evicted_total'", (n,))
            bufl.warning("%s BUFFER FULL (%d rows): EVICTED %d oldest UNSYNCED rows ts %d..%d (oldest-first)",
                         self.node_id, self.max_rows, n, lo, hi)
        self.db.execute("COMMIT")

    # ---- flusher thread ----------------------------------------------------
    def _track_state(self):
        st = "ONLINE" if self._online() else "OFFLINE"
        if st == self._state:
            return
        prev, self._state = self._state, st
        d = self.depth()
        if st == "OFFLINE":
            if prev is None:
                log.info("%s LINK waiting for first connection | buffering to SQLite, depth=%d",
                         self.node_id, d)
            else:
                log.warning("%s LINK ONLINE -> OFFLINE | buffering to SQLite, depth=%d", self.node_id, d)
        else:
            if prev is None:
                log.info("%s LINK ONLINE | %d rows pending", self.node_id, d)
            else:
                log.info("%s LINK OFFLINE -> ONLINE | link restored, %d rows pending", self.node_id, d)
            if d > REPLAY_MIN_BACKLOG:
                if self._restored_at is None:             # unplanned recovery (paho reconnected by itself)
                    self._restored_at = time.monotonic()
            else:
                self._restored_at = None

    def _run(self):
        while not self.stop_evt.is_set():
            self.wake.wait(0.5)
            self.wake.clear()
            self._track_state()
            if not self.link_enabled:
                continue
            if not self.transport.connected:
                self._try_reconnect()
                continue
            self._drain()

    def _try_reconnect(self):
        """Exponential backoff with jitter for OUR reconnects (after a deliberate drop).
        Unplanned drops are retried by paho with the same min/max (reconnect_delay_set)."""
        if not self.transport.needs_manual_reconnect or time.monotonic() < self._next_reconnect:
            return
        if self.transport.reconnect():
            self._rc_backoff = self.backoff_min
            return
        wait = self._rc_backoff * random.uniform(0.8, 1.2)
        log.warning("%s reconnect failed - next attempt in %.1fs (backoff %.0fs..%.0fs)",
                    self.node_id, wait, self.backoff_min, self.backoff_max)
        self._next_reconnect = time.monotonic() + wait
        self._rc_backoff = min(self._rc_backoff * 2, self.backoff_max)

    def _drain(self):
        backlog = self.depth()
        if backlog == 0:
            return
        replay = backlog > REPLAY_MIN_BACKLOG
        if replay:
            repl.info("%s REPLAY start | depth=%d batch_size=%d (oldest-first, original timestamps)",
                      self.node_id, backlog, self.batch_size)
        sent, t0 = 0, time.monotonic()
        while self._online() and not self.stop_evt.is_set():
            with self.lock:
                rows = self.db.execute(
                    "SELECT id, ts_ms, payload FROM readings WHERE synced=0 "
                    "ORDER BY ts_ms LIMIT ?", (self.batch_size,)).fetchall()
            if not rows:
                break
            batch = [{"ts": ts, "values": json.loads(p)} for _, ts, p in rows]
            tb = time.monotonic()
            if not self.transport.publish_batch(batch, self.publish_timeout):
                wait = self._pub_backoff
                log.warning("%s PUBLISH NOT CONFIRMED (%d rows stay in buffer) - retry in %.1fs",
                            self.node_id, len(rows), wait)
                with self.lock:
                    self.db.executemany("UPDATE readings SET attempts=attempts+1 WHERE id=?",
                                        [(i,) for i, _, _ in rows])
                self._pub_backoff = min(self._pub_backoff * 2, self.backoff_max)
                self.stop_evt.wait(wait)
                return
            self._pub_backoff = self.backoff_min
            now_ms = int(time.time() * 1000)
            with self.lock:                                     # PUBACK received -> mark synced
                self.db.execute("BEGIN")
                self.db.executemany("UPDATE readings SET synced=1, synced_ms=?, replayed=?, "
                                    "attempts=attempts+1 WHERE id=?",
                                    [(now_ms, int(replay), i) for i, _, _ in rows])
                self.db.execute("COMMIT")
            sent += len(rows)
            if replay:
                dt = max(1e-6, time.monotonic() - tb)
                repl.info("%s REPLAY batch rows=%d ts=%d..%d sent=%d remaining=%d (%.0f rows/s)",
                          self.node_id, len(rows), rows[0][1], rows[-1][1], sent, self.depth(),
                          len(rows) / dt)
        if replay and sent:
            secs = max(1e-6, time.monotonic() - t0)
            rec = (time.monotonic() - self._restored_at) if self._restored_at else secs
            self._restored_at = None
            repl.info("%s REPLAY complete | rows=%d secs=%.2f rate=%.1f rows/s recovery_s=%.2f "
                      "depth_before=%d", self.node_id, sent, secs, sent / secs, rec, backlog)
