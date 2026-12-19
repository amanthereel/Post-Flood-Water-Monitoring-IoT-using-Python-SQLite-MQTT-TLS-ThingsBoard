"""
config.py - static configuration for the virtual ESP32-S3 edge nodes.

Everything tunable about the *physics* lives here (or in water_model.PROFILES),
so the manuscript can cite one place for every coefficient.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class NodeConfig:
    node_id: str          # used in logs / DB rows
    name: str             # human-readable site name (ThingsBoard device label)
    latitude: float       # required by the GIS map widget
    longitude: float
    token_env: str        # name of the env var holding the ThingsBoard Access Token
    # per-node baseline offsets so the three nodes are not identical clones
    ph_mean: float = 7.2
    turb_mean: float = 4.5
    tds_mean: float = 185.0
    temp_mean: float = 20.0
    flow_mean: float = 13.0


# NOTE: coordinates are APPROXIMATE (Rasuwa / Trishuli corridor). Replace with
# the exact sites chosen in Task 1 if they differ.
NODES = [
    NodeConfig("node-1", "Dhunche Intake",        28.1065, 85.2976, "NODE1_TOKEN",
               ph_mean=7.25, turb_mean=4.0, tds_mean=170.0, temp_mean=19.5, flow_mean=14.0),
    NodeConfig("node-2", "Syaphrubesi Tank",      28.1636, 85.3317, "NODE2_TOKEN",
               ph_mean=7.10, turb_mean=5.0, tds_mean=200.0, temp_mean=20.0, flow_mean=11.5),
    NodeConfig("node-3", "Trishuli Bazaar Point", 27.9167, 85.1500, "NODE3_TOKEN",
               ph_mean=7.35, turb_mean=4.5, tds_mean=185.0, temp_mean=20.5, flow_mean=13.0),
]

# --- Nominal baseline ranges from the assignment brief (used as clamps) ------
RANGES = {
    "ph":    (6.8, 7.6),
    "turb":  (2.0, 8.0),
    "tds":   (120.0, 250.0),
    "temp":  (16.0, 24.0),
    "flow":  (8.0, 18.0),
}

# --- Coupling coefficients (justified in manuscript section 6.1) -------------
TURB_PEAK_NTU = 800.0   # turbidity excess at contamination index c = 1 (brief: 100-800)
TDS_GAIN_PPM_PER_NTU = 1.1   # dTDS = gain * TURB_PEAK * c_lag  -> ~+500 ppm at c = 0.6
PH_FLOOR = 5.9          # physical floor: organic-acid buffering stops pH falling further
PH_K = 3.0              # steepness of the tanh saturation
TEMP_COOLING_C = 1.5    # cold runoff cools the water by up to 1.5 C at c = 1
FLOW_TRANSIENT_AMP = 0.5  # pressure-transient amplitude (fraction of flow) at severity 1
FLOW_SUSTAINED_LOSS = 0.15  # fraction of flow lost to the breach at c = 1
TEMP_DIURNAL_AMP_C = 3.0   # diurnal swing +-3 C keeps water inside the 16-24 C band
TURB_SENSOR_MAX = 1000.0  # TS-300B saturation

# --- Thresholds mirrored from the ThingsBoard alarm table (ground-truth log) -
# (key, op, trip, clear, label)
THRESHOLDS = [
    ("turbidity_ntu", ">",  50.0,  40.0,  "High Turbidity (Warning)"),
    ("turbidity_ntu", ">",  200.0, 150.0, "Gross Contamination (Critical)"),
    ("tds_ppm",       ">",  500.0, 450.0, "High TDS (Critical)"),
    ("ph",            "<",  6.5,   6.7,   "pH Low (Critical)"),
    ("flow_lpm",      "==", 0.0,   0.0,   "Supply Interruption (Major)"),
]

# --- Store-and-forward (Member 2) -------------------------------------------
BUFFER_MAX_ROWS = 5000   # per node; Task 2 sized 4,032 rows = 14 days @ 5 min. Here 5000 rows @ 2 s ~ 2.8 h
BATCH_SIZE = 50          # rows per MQTT publish on replay (sweep with bench_flush.py, report the optimum)
BACKOFF_MIN_S = 1.0      # first retry: recovers quickly from a transient glitch
BACKOFF_MAX_S = 30.0     # cap for the lab/demo. Field firmware: ~300 s (see README energy argument)
