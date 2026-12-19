"""mqtt_probe.py - ONE connection to ThingsBoard with full paho logging, to see why a link drops.
    python mqtt_probe.py                      # TLS, port from .env (8883)
    python mqtt_probe.py --port 1883 --no-tls # plaintext comparison
    python mqtt_probe.py --node 2
Stop every other simulator first (Get-Process python | Stop-Process)."""
import argparse, json, logging, os, ssl, sys, time
from pathlib import Path
import paho.mqtt.client as mqtt

def load_env():
    for line in Path(".env").read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip().strip('"'))

ap = argparse.ArgumentParser()
ap.add_argument("--node", type=int, default=1); ap.add_argument("--port", type=int)
ap.add_argument("--no-tls", action="store_true"); a = ap.parse_args()
load_env()
host = os.environ["THINGSBOARD_HOST"]; port = a.port or int(os.environ.get("THINGSBOARD_PORT", 8883))
token = os.environ[f"NODE{a.node}_TOKEN"]
logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(message)s")
print(f"host={host} port={port} tls={not a.no_tls} token={token[:4]}...{token[-3:]} (len {len(token)})")
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"probe-{os.getpid()}")
c.enable_logger(logging.getLogger("paho"))
c.username_pw_set(token)
if not a.no_tls: c.tls_set()
c.on_connect = lambda cl, u, f, rc, p=None: print(">>> CONNACK:", rc)
c.on_disconnect = lambda cl, u, f, rc, p=None: print(">>> DISCONNECT:", rc)
try:
    c.connect(host, port, keepalive=60)
except ssl.SSLError as e:
    sys.exit(f">>> TLS ERROR: {e}  (certificate / interception problem)")
except OSError as e:
    sys.exit(f">>> SOCKET ERROR: {e}  (port blocked / DNS)")
c.loop_start(); time.sleep(4)
info = c.publish("v1/devices/me/telemetry", json.dumps({"probe": 1}), qos=1)
info.wait_for_publish(timeout=10); print(">>> PUBACK received:", info.is_published())
time.sleep(2); c.loop_stop(); c.disconnect()
