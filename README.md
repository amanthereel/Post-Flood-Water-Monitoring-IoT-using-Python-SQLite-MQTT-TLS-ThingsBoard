# Post-Flood Water Contamination Monitoring: Edge Resilience & Cloud Visualisation

**ITS67404 Internet of Things | Assessment Task 3 | Software Implementation, Edge Resilience & Cloud Visualisation**

| | |
|---|---|
| Group | GroupAA |
| Members | `<Pratik Acharya>`, `<Aman Kumar Sah>`, `<Sumina Maharjan>` |
| Deployment context | Post-flood drinking-water monitoring, Trishuli corridor, Nepal |
| Stack | Python 3 virtual ESP32-S3 nodes, SQLite, MQTT over TLS (paho-mqtt 2.x), ThingsBoard Cloud |

---

## 1. What this project does

Three virtual ESP32-S3 water-quality nodes publish pH, turbidity, TDS, water temperature, flow, GPS position and signal strength to ThingsBoard. The design question is *what happens to the data when the network fails during a contamination event*, because in a post-flood setting the link is least reliable exactly when the data matters most.

The answer implemented here is a **store-and-forward edge**: every reading is written durably to SQLite *before* any network attempt, and only deleted from the "pending" set after the broker acknowledges it. A scenario engine drives repeatable contamination events, supply interruptions and link outages so every claim can be measured rather than asserted.

```
 Scenario engine ──► Water model ──► Reading ──► SQLite (WAL, fsync)  ──►  Flusher  ──► MQTT/TLS 8883 ──► ThingsBoard
 (JSON + keyboard)   (OU + events)   (epoch-ms)   INSERT first             oldest-first    QoS 1, PUBACK       dashboard + alarms
                                         │                                batches                                  ▲
                                         └──► ground_truth.csv, breaches.csv ──► metrics.py / tb_verify.py ─────────┘ (cross-check)
```

### Nodes

| Node | Location | Lat, Lon |
|---|---|---|
| node-1 | Dhunche Intake | 28.1065, 85.2976 |
| node-2 | Syaphrubesi Tank | 28.1636, 85.3317 |
| node-3 | Trishuli Bazaar Point | 27.9167, 85.1500 |

---

## 2. Repository layout (submission ZIP)

```
GroupAA_Assessment-03_Implementation/
├── README.md                    this file
├── edge_sim/
│   ├── config.py                every coefficient, threshold and node definition
│   ├── water_model.py           baseline processes, contamination event, parameter coupling
│   ├── scenario.py              JSON timeline + keyboard commands (one apply() path)
│   ├── simlog.py                structured, colour-coded logging
│   ├── sinks.py                 Sink interface, console sink, direct MQTT sink
│   ├── store_forward.py         SQLite store-and-forward sink + MQTT transport
│   ├── schema.sql               database DDL
│   ├── simulator.py             main loop and CLI
│   ├── scenarios/               demo, baseline, quick, metrics, sweep (JSON)
│   ├── selftest.py              30 model checks against the brief
│   ├── test_store_forward.py    store-and-forward checks against a fake broker
│   ├── metrics.py               latency, delivery, recovery, replay throughput
│   ├── plot_run.py, plot_resilience.py   figures for the manuscript
│   ├── tb_provision.py          ThingsBoard profile, alarm rules, devices (REST API)
│   ├── tb_verify.py             data loss and alarm delay measured in ThingsBoard
│   ├── tb_clear_alarms.py       optional demo-reset helper
│   └── .env.example             template, real tokens are NOT submitted
├── thingsboard/
│   ├── dashboard.json           exported dashboard
│   ├── device_profile.json      exported profile with alarm rules
│   └── marker_color.js          map marker colour function
├── evidence/                    screenshots, console log, metrics output
└── docs/                        Appendix A (AI-use declaration), group information
```

---

## 3. Quick start

```bash
pip install paho-mqtt python-dotenv matplotlib requests
cp .env.example .env            # then fill THINGSBOARD_HOST / PORT / NODE1-3_TOKEN
```

`.env`:

```
THINGSBOARD_HOST=mqtt.thingsboard.cloud
THINGSBOARD_PORT=8883
NODE1_TOKEN=...
NODE2_TOKEN=...
NODE3_TOKEN=...
```

| Goal | Command |
|---|---|
| Verify the physical model against the brief | `python selftest.py` |
| Verify store-and-forward logic (no network) | `python test_store_forward.py` |
| Instant offline run, writes `logs/` | `python simulator.py --fast --scenario demo` |
| Real-time rehearsal against a fake broker | `python simulator.py --dry-run --scenario demo` |
| **Live demo, TLS 8883** | `python simulator.py --scenario demo` |
| Baseline only, drive by keyboard | `python simulator.py --scenario baseline` |
| Show ring-buffer eviction | `python simulator.py --scenario demo --buffer-max 40` |
| Failure case: no buffering | `python simulator.py --scenario demo --direct` |
| Provision ThingsBoard | `python tb_provision.py` (needs `TB_URL`, `TB_USERNAME`, `TB_PASSWORD`) |

Keyboard commands while running: `e [n] [sev]` contamination, `s [n]` supply cut, `r [n]` restore, `o` outage start, `u` outage end, `q` quit (`n` omitted means all nodes).

> The port must be **8883** (TLS). Port 1883 is plaintext MQTT. The log line `MQTT connected (TLS)` confirms encryption is active.

---

## 4. Design and justification

### 4.1 Virtual sensor model (`water_model.py`)

* **Baselines** are Ornstein-Uhlenbeck processes (mean-reverting, so they wander realistically rather than random-walk away) clamped to the nominal ranges in the brief. Temperature adds a diurnal sinusoid peaking at 15:00 (±3 °C).
* **Contamination index c(t)** has a sin² rise, a hold, and an exponential washout. Overlapping events combine as `1 − ∏(1 − cᵢ)`, so two simultaneous events never exceed physical bounds.
* **Parameters are coupled, not independent.** Turbidity follows c directly (peak excess 800 NTU × severity). TDS follows a *lagged* c at 1.1 ppm per NTU of excess. pH falls by a saturating `tanh` toward a floor of 5.9. Temperature gets a small cooling term. Flow shows a damped pressure transient plus a sustained loss, and a full supply cut produces exactly 0.0 L/min.
* Two time profiles: `demo` (rise 25 s, hold 20 s, τ 60 s, so a whole event fits a 15-minute demo) and `realistic` (hours).
* Seeded RNG (`--seed`) makes every run repeatable.

### 4.2 Scenario engine (`scenario.py`)

A JSON timeline and a live keyboard thread both go through **one** `apply()` function, so a rehearsed timeline and a manual demo intervention behave identically. Actions: `contamination`, `supply_cut`, `supply_restore`, `outage_start`, `outage_end`, `end`.

### 4.3 Store-and-forward (`store_forward.py`, `schema.sql`)

| Decision | Choice | Reason |
|---|---|---|
| Persistence order | **INSERT first, publish later** | A crash or link loss at any instant cannot lose an acquired reading. |
| Durability | SQLite WAL, `synchronous=FULL` | Survives power loss, not just process death. |
| When a row is "synced" | Only after **PUBACK** (QoS 1, `wait_for_publish`) | Publishing to a socket is not delivery. |
| Delivery semantics | At-least-once | ThingsBoard overwrites a duplicate with the same key and timestamp, so duplicates are harmless. |
| Replay order | Oldest first, in batches, original epoch-ms timestamps preserved | Charts show the event when it *happened*, not when it was uploaded. |
| Buffer full | Ring buffer: drop already-synced rows first, then oldest unsynced; every eviction logged and counted | The newest data describes the current hazard. Dropping new readings would freeze the picture at the start of the outage. |
| Reconnect | Exponential backoff 1 → 30 s with ±20 % jitter, plus paho `reconnect_delay_set` | Fast recovery from glitches, no thundering herd. |
| Failure taxonomy | `AUTH FAILURE (retrying will not help)` vs `NETWORK FAILURE` | An operator needs to know whether to fix credentials or wait for the link. |
| Observability | `buffer_depth` added to every telemetry row | Drives the dashboard status widget and the resilience figure. |

**Energy argument for the backoff cap.** From the Task 2 energy budget, a full TLS reconnect costs about 6.8 J. A 30 s cap means 120 attempts per hour (about 0.23 Wh/h, acceptable on a bench). A 300 s cap means 12 per hour (about 0.023 Wh/h), so a 37 Wh field battery survives an outage longer than 14 days. The simulator defaults to 30 s for demo visibility; use `--backoff-max 300` for the field-realistic figure.

**Latency definition.** PUBACK time minus acquisition timestamp (ThingsBoard keeps no separate receipt time). Live and replayed rows are reported separately via a `replayed` flag, because a replayed row's "latency" is its outage duration, not network delay.

### 4.4 ThingsBoard (`tb_provision.py`, `thingsboard/`)

* A `WaterQualityNode` device profile with **six alarm rules**: High Turbidity (Warning), Gross Contamination (Critical), pH Low (Critical), High TDS (Critical), Supply Interruption (Major), plus a connectivity/inactivity rule. Each has a matching clear condition.
* `inactivityTimeout` is set to 30 s per device for demo scale. The Task 2 requirement R7 is 45 minutes; the shortened value is a demo concession only.
* The dashboard contains a map with severity-coloured markers (`marker_color.js`), per-parameter time series, a multi-parameter overlay, the alarm table, and a node-status widget showing `buffer_depth`.

---

## 5. Evaluation method

Metrics come from **ground truth, not from the system under test**. The simulator writes every reading it generates to `ground_truth_<run>.csv` and every threshold crossing to `breaches_<run>.csv` *before* any network involvement. Results are then cross-checked in two independent places: the local SQLite state (`metrics.py`) and the ThingsBoard time-series API (`tb_verify.py`).

```bash
python simulator.py --scenario metrics --interval 1 --quiet-data   # about 12 minutes, TLS
python metrics.py <run_id>        # -> logs/metrics_<run_id>.json
python tb_verify.py <run_id>      # data loss + alarm delay as seen IN ThingsBoard
```

The `metrics` scenario (700 s) contains three contamination events (live alarm delay), a supply cut, and one 120 s link outage (recovery, flush, loss).

### Batch-size sweep

```powershell
foreach ($b in 1,10,25,50,100) { python simulator.py --scenario sweep --interval 1 --quiet-data --batch-size $b }
```

Run `metrics.py` on each run and record `rows_per_s` and `recovery_s`.

### Results

> Fill from `logs/metrics_<run_id>.json` and `tb_verify.py` output. Do not submit with placeholders.

| Metric | How obtained | Result |
|---|---|---|
| End-to-end latency, live rows (n ≥ 200) | PUBACK time − acquisition ts, `latency_ms_live` | mean `__` ms, median `__` ms, p95 `__` ms |
| Data loss across the outage | Generated vs. present in ThingsBoard after replay (`tb_verify.py`) | `__` of `__` rows (`__` %) |
| Delivery ratio | `synced / generated` (`metrics.py`) | `__` % |
| Recovery time after link restored | Link-up to replay complete, `replays[].recovery_s` | `__` s for `__` buffered rows |
| Replay throughput | `rows / secs`, `replays[].rows_per_s` | `__` rows/s |
| Alarm activation delay | Breach ts in `breaches.csv` → alarm created in ThingsBoard (`tb_verify.py`) | mean `__` ms, max `__` ms |
| Optimal replay batch size | Sweep of 1 / 10 / 25 / 50 / 100 | `__` rows per message (largest size that completes without the connection dropping) |

### Known limitation found during testing

With large replay batches on ThingsBoard Cloud, the broker closed the connection shortly after a single message carrying a large number of data points. Smaller batches replayed cleanly. This is consistent with a per-message or per-second ingestion limit on the account tier, though the exact limit was determined empirically rather than documented, and the batch size is therefore a configurable parameter (`--batch-size`) rather than a hard-coded constant. The sink keeps the unsent rows and retries, so the failure mode is delayed delivery, never data loss.

---

## 6. Testing

| Suite | Scope | Run |
|---|---|---|
| `selftest.py` | 30 checks of the sensor model against the brief: ranges, decimal places, coupling directions, flow = 0.0 under supply cut | `python selftest.py` |
| `test_store_forward.py` | Durable insert before publish, synced only after ack, oldest-first replay, timestamp preservation, eviction order, backoff bounds, `synchronous=FULL` | `python test_store_forward.py` |

Both suites run offline against a fake broker, so they are deterministic and need no credentials.

---

## 7. Limitations and honest caveats

* The nodes are **simulated**. Sensor noise, drift and fouling are modelled only as far as the brief requires; no physical calibration data was used.
* The TDS-per-NTU coefficient (1.1) is a modelling assumption for demonstrating coupling, not a field-calibrated constant.
* Device clocks are assumed synchronised. Clock drift on a real ESP32 without NTP would shift the timestamps of buffered rows and is out of scope.
* Data-point throttling on a free ThingsBoard Cloud tier limits how large a replay batch can be (see section 5).
* Credentials are never committed: `.env` and `tokens.env` are excluded from the submission and any token that appeared in a screenshot should be regenerated.

---

## 8. Contribution

| Member | Responsibility |
|---|---|
| Member 1 | Edge simulation, water model, scenario engine, structured logging, ground-truth outputs |
| Member 2 | SQLite store-and-forward, MQTT/TLS transport, backoff, eviction, metrics tooling |
| Member 3 | ThingsBoard provisioning, alarm rules, dashboard, verification scripts |

