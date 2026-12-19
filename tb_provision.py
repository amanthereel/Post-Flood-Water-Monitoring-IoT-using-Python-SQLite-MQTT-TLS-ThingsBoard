#!/usr/bin/env python3
"""tb_provision.py - create the Device Profile (6 alarm rules), 3 devices, tokens, inactivity timeout
through the ThingsBoard REST API (stdlib only). Idempotent: re-running updates the profile.

    export TB_URL=https://eu.thingsboard.cloud   TB_USERNAME=you@example.com   TB_PASSWORD=...
    python tb_provision.py                 # provision + write tokens.env
    python tb_provision.py --print-profile # just print the profile JSON (no network)

NOTE: written from the ThingsBoard REST/alarm-rule schema; run it once on your tenant and check the
profile's 'Alarm rules' tab in the UI. If your ThingsBoard version rejects a field, the error body
is printed - fix that field, or create the rule by hand (steps in the guide).
"""
import json, os, sys, uuid, urllib.error, urllib.request
import config as C

PROFILE = "WaterQualityNode"
INACTIVITY_MS = 30_000          # Node Inactive: no telemetry for 30 s (demo scale; field = 45 min, Task 2 R7)
SUPPLY_DURATION_S = 10          # flow == 0 must persist this long ("sustained")


# ----------------------- alarm-rule JSON builders --------------------------
def _v(x): return {"defaultValue": x, "userValue": None, "dynamicValue": None}
def num(op, x): return {"type": "NUMERIC", "operation": op, "value": _v(x)}

def flt(key, predicate, vtype="NUMERIC", ktype="TIME_SERIES"):
    return {"key": {"type": ktype, "key": key}, "valueType": vtype, "value": None, "predicate": predicate}

def cond(filters, spec=None):
    return {"condition": filters, "spec": spec or {"type": "SIMPLE"}}

def rule(c): return {"condition": c, "schedule": None, "alarmDetails": None, "dashboardId": None}

def alarm(name, severity, create, clear):
    return {"id": str(uuid.uuid4()), "alarmType": name,
            "createRules": {severity: rule(create)}, "clearRule": rule(clear),
            "propagate": False, "propagateToOwner": False, "propagateToTenant": False,
            "propagateRelationTypes": None}

def complex_pred(op, key, c1, c2):
    """(key c1) OP (key c2) on ONE telemetry key; c = (operation, value)."""
    return flt(key, {"type": "COMPLEX", "operation": op,
                     "predicates": [num(*c1), num(*c2)]})

def build_alarms():
    t, p, d, f = "turbidity_ntu", "ph", "tds_ppm", "flow_lpm"
    return [
        alarm("High Turbidity", "WARNING",  cond([flt(t, num("GREATER", 50))]),  cond([flt(t, num("LESS", 40))])),
        alarm("Gross Contamination", "CRITICAL", cond([flt(t, num("GREATER", 200))]), cond([flt(t, num("LESS", 150))])),
        alarm("pH Out of Range", "CRITICAL",
              cond([complex_pred("OR", p, ("LESS", 6.5), ("GREATER", 8.5))]),
              cond([complex_pred("AND", p, ("GREATER_OR_EQUAL", 6.7), ("LESS_OR_EQUAL", 8.3))])),
        alarm("High TDS", "CRITICAL", cond([flt(d, num("GREATER", 500))]), cond([flt(d, num("LESS", 450))])),
        alarm("Supply Interruption", "MAJOR",
              cond([flt(f, num("EQUAL", 0))],
                   {"type": "DURATION", "unit": "SECONDS", "predicate": _v(SUPPLY_DURATION_S)}),
              cond([flt(f, num("GREATER", 0))])),
        alarm("Node Inactive", "CRITICAL",
              cond([flt("active", {"type": "BOOLEAN", "operation": "EQUAL", "value": _v(False)},
                        vtype="BOOLEAN", ktype="ATTRIBUTE")]),
              cond([flt("active", {"type": "BOOLEAN", "operation": "EQUAL", "value": _v(True)},
                        vtype="BOOLEAN", ktype="ATTRIBUTE")])),
    ]

def profile_body(existing=None):
    body = existing or {"name": PROFILE, "type": "DEFAULT", "transportType": "DEFAULT",
                        "provisionType": "DISABLED",
                        "description": "Post-flood water-quality node (ITS67404 Task 3)",
                        "profileData": {"configuration": {"type": "DEFAULT"},
                                        "transportConfiguration": {"type": "DEFAULT"},
                                        "provisionConfiguration": {"type": "DISABLED"}}}
    body["profileData"]["alarms"] = build_alarms()
    return body


# ----------------------------- REST client ---------------------------------
class TB:
    def __init__(self, url):
        self.url, self.tok = url.rstrip("/"), None

    def call(self, method, path, body=None, ok404=False):
        req = urllib.request.Request(self.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if self.tok:
            req.add_header("X-Authorization", "Bearer " + self.tok)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            sys.exit(f"HTTP {e.code} on {method} {path}: {e.read().decode(errors='replace')[:600]}")

    def login(self, user, pw):
        self.tok = self.call("POST", "/api/auth/login", {"username": user, "password": pw})["token"]


def main():
    if "--print-profile" in sys.argv:
        print(json.dumps(profile_body(), indent=2)); return
    url, user, pw = (os.getenv(k) for k in ("TB_URL", "TB_USERNAME", "TB_PASSWORD"))
    if not (url and user and pw):
        sys.exit("set TB_URL, TB_USERNAME, TB_PASSWORD")
    tb = TB(url); tb.login(user, pw)
    print("logged in")

    page = tb.call("GET", f"/api/deviceProfiles?pageSize=100&page=0&textSearch={PROFILE}")
    found = next((p for p in page["data"] if p["name"] == PROFILE), None)
    prof = tb.call("POST", "/api/deviceProfile", profile_body(found))
    print(("updated" if found else "created"), "device profile", PROFILE, "with", len(build_alarms()), "alarm rules")
    pid = prof["id"]["id"]

    lines = []
    for n in C.NODES:
        dev = tb.call("GET", f"/api/tenant/devices?deviceName={n.node_id}", ok404=True)
        if not dev:
            dev = tb.call("POST", "/api/device", {"name": n.node_id, "label": n.name,
                          "deviceProfileId": {"id": pid, "entityType": "DEVICE_PROFILE"}})
            print("created device", n.node_id)
        else:
            print("device exists:", n.node_id)
        did = dev["id"]["id"]
        token = tb.call("GET", f"/api/device/{did}/credentials")["credentialsId"]
        tb.call("POST", f"/api/plugins/telemetry/DEVICE/{did}/attributes/SERVER_SCOPE",
                {"inactivityTimeout": INACTIVITY_MS, "latitude": n.latitude, "longitude": n.longitude})
        lines.append(f"{n.token_env}={token}")
        print(f"  {n.node_id}: inactivityTimeout={INACTIVITY_MS} ms, token recorded")
    open("tokens.env", "w").write("\n".join(lines) + "\n")
    print("\nwrote tokens.env  (copy the lines into .env; NEVER commit or screenshot this file)")


if __name__ == "__main__":
    main()
