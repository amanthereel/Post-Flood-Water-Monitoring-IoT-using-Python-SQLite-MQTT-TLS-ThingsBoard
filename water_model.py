"""
water_model.py - physically-motivated water-quality generator for ONE edge node.

Design (all time arguments are seconds of scenario time, `t`):

  baseline  : Ornstein-Uhlenbeck (mean-reverting) processes, clamped to the
              nominal ranges in the brief -> slow wander, not white noise.
  temp      : diurnal sinusoid (peak ~15:00) + OU noise.
  event     : rainfall-triggered contamination index c(t) in [0,1]:
                 rise  (sin^2 ease, minutes in 'realistic' profile)
                 hold  (peak)
                 wash  (exponential washout, tau = tens of minutes)
  coupling  : ONE hidden driver c(t) feeds all five parameters:
                 turbidity  <- c            (immediate)
                 TDS, pH    <- c_lag        (dissolved load / chemistry lag)
                 temp       <- c_lag        (cold runoff)
                 flow       <- breach pressure transient + sustained loss
  supply    : explicit interruption state with ramp -> flow exactly 0.0.
"""
import math
import random
from dataclasses import dataclass

import config as C


# --------------------------------------------------------------------------
# Event time-constant profiles
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Profile:
    rise_s: float        # fast turbidity rise
    hold_s: float        # time at peak
    tau_s: float         # exponential washout time constant
    lag_s: float         # first-order lag of dissolved-load / chemistry response
    ptrans_tau_s: float  # decay of the flow pressure transient
    ptrans_period_s: float  # oscillation period of the pressure transient
    supply_ramp_s: float  # time for flow to fall to / recover from zero


PROFILES = {
    # compressed so a 15-minute demo shows the whole life-cycle
    "demo":      Profile(rise_s=25, hold_s=20, tau_s=60,   lag_s=12,  ptrans_tau_s=8,   ptrans_period_s=6,  supply_ramp_s=4),
    # realistic: minutes to rise, tens of minutes to hours to wash out
    "realistic": Profile(rise_s=300, hold_s=600, tau_s=1800, lag_s=240, ptrans_tau_s=120, ptrans_period_s=90, supply_ramp_s=60),
}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
class OU:
    """Exact-discretisation Ornstein-Uhlenbeck process (stable for any dt)."""

    def __init__(self, rng, mean, sigma, tau, lo=None, hi=None):
        self.rng, self.mean, self.sigma, self.tau = rng, mean, sigma, tau
        self.lo, self.hi = lo, hi
        self.x = mean + rng.gauss(0, sigma)

    def step(self, dt):
        a = math.exp(-dt / self.tau)
        self.x = self.mean + (self.x - self.mean) * a + \
            self.sigma * math.sqrt(1 - a * a) * self.rng.gauss(0, 1)
        if self.lo is not None:
            self.x = max(self.lo, min(self.hi, self.x))
        return self.x


@dataclass
class Event:
    start: float
    severity: float      # 0..1 ; peak turbidity excess = severity * TURB_PEAK_NTU
    profile: Profile

    def intensity(self, t):
        x, p = t - self.start, self.profile
        if x < 0:
            return 0.0
        if x < p.rise_s:                       # fast rise (smooth S-curve)
            return self.severity * math.sin(0.5 * math.pi * x / p.rise_s) ** 2
        if x < p.rise_s + p.hold_s:            # peak
            return self.severity
        return self.severity * math.exp(-(x - p.rise_s - p.hold_s) / p.tau_s)  # washout

    def phase(self, t):
        x, p = t - self.start, self.profile
        if x < p.rise_s:
            return "RISING"
        if x < p.rise_s + p.hold_s:
            return "PEAK"
        return "WASHOUT"

    def finished(self, t):
        return (t - self.start) > self.profile.rise_s + self.profile.hold_s and self.intensity(t) < 0.002


# --------------------------------------------------------------------------
# The node model
# --------------------------------------------------------------------------
class WaterNode:
    def __init__(self, cfg: C.NodeConfig, profile: Profile, seed: int,
                 start_hour: float = 8.0, diurnal_speedup: float = 1.0):
        self.cfg, self.p = cfg, profile
        self.rng = random.Random(seed)             # per-node RNG -> repeatable runs
        r = self.rng
        R = C.RANGES
        self.ph_b = OU(r, cfg.ph_mean, 0.08, 120, *R["ph"])
        self.turb_b = OU(r, cfg.turb_mean, 1.0, 90, *R["turb"])
        self.tds_b = OU(r, cfg.tds_mean, 20.0, 300, *R["tds"])
        self.temp_n = OU(r, 0.0, 0.15, 60)          # noise around the diurnal curve
        self.flow_b = OU(r, cfg.flow_mean, 1.2, 60, *R["flow"])
        self.rssi_b = OU(r, -80.0, 4.0, 120, -105, -60)

        self.start_hour, self.speedup = start_hour, diurnal_speedup
        self.events: list[Event] = []
        self.c_lag = 0.0                            # lagged contamination index
        self.supply_on = True                       # command state
        self.supply_factor = 1.0                    # 1 = full supply, 0 = interrupted
        self._t_last = None
        self.state = "NORMAL"

    # ---- commands (called by the scenario engine) -------------------------
    def trigger_event(self, t, severity):
        self.events.append(Event(t, max(0.05, min(1.0, severity)), self.p))

    def set_supply(self, on: bool):
        self.supply_on = on

    # ---- derived quantities -----------------------------------------------
    def contamination(self, t):
        """Combined index of overlapping events: 1 - prod(1 - c_i), stays in [0,1]."""
        prod = 1.0
        for e in self.events:
            prod *= 1.0 - e.intensity(t)
        return 1.0 - prod

    def _classify(self, t, c):
        if not self.supply_on or self.supply_factor < 0.01:
            return "SUPPLY_INTERRUPTION"
        live = [e for e in self.events if e.intensity(t) > 0.02]
        if c < 0.02 or not live:
            return "NORMAL"
        return max(live, key=lambda e: e.intensity(t)).phase(t)

    def _pressure_transient(self, t):
        """Damped oscillation at the moment of each breach (water-hammer-like)."""
        s = 0.0
        for e in self.events:
            x = t - e.start
            if x >= 0:
                s += (C.FLOW_TRANSIENT_AMP * e.severity *
                      math.exp(-x / self.p.ptrans_tau_s) *
                      math.sin(2 * math.pi * x / self.p.ptrans_period_s))
        return s

    # ---- one simulation step ----------------------------------------------
    def step(self, t, default_dt=2.0):
        dt = default_dt if self._t_last is None else max(1e-3, t - self._t_last)
        self._t_last = t

        # drivers
        c = self.contamination(t)
        alpha = 1.0 - math.exp(-dt / self.p.lag_s)
        self.c_lag += alpha * (c - self.c_lag)      # dissolved load / chemistry lags silt
        self.events = [e for e in self.events if not e.finished(t)]

        # supply ramp
        target = 1.0 if self.supply_on else 0.0
        step = dt / self.p.supply_ramp_s
        self.supply_factor += max(-step, min(step, target - self.supply_factor))

        # baselines
        ph0, tb0, td0 = self.ph_b.step(dt), self.turb_b.step(dt), self.tds_b.step(dt)
        fl0, rssi = self.flow_b.step(dt), self.rssi_b.step(dt)
        hour = (self.start_hour + t * self.speedup / 3600.0) % 24
        temp0 = self.cfg.temp_mean + C.TEMP_DIURNAL_AMP_C * math.sin(2 * math.pi * (hour - 9.0) / 24.0) \
            + self.temp_n.step(dt)                  # peak at 15:00
        temp0 = max(C.RANGES["temp"][0], min(C.RANGES["temp"][1], temp0))

        rng = self.rng
        # --- coupled outputs -------------------------------------------------
        turb = (tb0 + c * C.TURB_PEAK_NTU) * (1 + rng.gauss(0, 0.03 if c > 0.02 else 0.01))
        turb = max(0.0, min(C.TURB_SENSOR_MAX, turb))

        tds = td0 + C.TDS_GAIN_PPM_PER_NTU * C.TURB_PEAK_NTU * self.c_lag + rng.gauss(0, 1.5)

        ph = ph0 - (ph0 - C.PH_FLOOR) * math.tanh(C.PH_K * self.c_lag) + rng.gauss(0, 0.015)
        ph = max(C.PH_FLOOR - 0.1, ph)              # hard physical floor

        temp = temp0 - C.TEMP_COOLING_C * self.c_lag

        flow = fl0 * (1 + self._pressure_transient(t)) * (1 - C.FLOW_SUSTAINED_LOSS * c) \
            + rng.gauss(0, 0.1)
        flow = max(0.3, flow) * self.supply_factor
        if self.supply_factor <= 0.0:
            flow = 0.0                              # exact zero -> 'flow == 0' alarm
        elif round(flow, 1) == 0.0:
            flow = 0.1                              # never report a fake zero while ramping

        if not self.events and c < 0.01 and self.c_lag < 0.01:
            ph = max(C.RANGES["ph"][0], min(C.RANGES["ph"][1], ph))
            turb = max(C.RANGES["turb"][0], min(C.RANGES["turb"][1], turb))
            tds = max(C.RANGES["tds"][0], min(C.RANGES["tds"][1], tds))
            if self.supply_on and self.supply_factor >= 1.0:
                flow = max(C.RANGES["flow"][0], min(C.RANGES["flow"][1], flow))

        self.state = self._classify(t, c)
        return {
            "ph": round(ph, 2),
            "turbidity_ntu": round(turb, 1),
            "tds_ppm": float(round(tds)),
            "water_temp_c": round(temp, 1),
            "flow_lpm": round(flow, 1),
            "latitude": self.cfg.latitude,
            "longitude": self.cfg.longitude,
            "rssi_dbm": int(round(rssi)),
        }
