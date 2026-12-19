-- schema.sql : edge-node store-and-forward buffer (one database file per node)
-- Applied automatically by store_forward.py; included for the submission.

PRAGMA journal_mode = WAL;      -- write-ahead log: crash/power-loss safe, readers never block the writer
PRAGMA synchronous  = FULL;     -- fsync each commit; a reading is durable before any publish attempt

CREATE TABLE IF NOT EXISTS readings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id    TEXT    NOT NULL,
    ts_ms      INTEGER NOT NULL,                 -- ACQUISITION time, Unix epoch ms (UTC); never rewritten
    payload    TEXT    NOT NULL,                 -- JSON telemetry values (ph, turbidity_ntu, ..., buffer_depth)
    synced     INTEGER NOT NULL DEFAULT 0 CHECK (synced IN (0, 1)),   -- 1 only after MQTT PUBACK
    synced_ms  INTEGER,                          -- wall-clock time the PUBACK was received
    attempts   INTEGER NOT NULL DEFAULT 0,       -- publish attempts (diagnostics)
    replayed   INTEGER NOT NULL DEFAULT 0        -- 1 if delivered as part of a backlog replay (vs live)
);

-- replay query: WHERE synced = 0 ORDER BY ts_ms LIMIT :batch
CREATE INDEX IF NOT EXISTS idx_unsynced ON readings (synced, ts_ms);

CREATE TABLE IF NOT EXISTS buffer_stats (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
INSERT OR IGNORE INTO buffer_stats (key, value) VALUES ('evicted_total', 0);
