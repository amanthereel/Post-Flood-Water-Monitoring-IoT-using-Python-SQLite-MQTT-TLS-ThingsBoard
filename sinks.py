"""
sinks.py - where generated readings go.

The simulator only produces `Reading`s and calls `sink.submit()`. The scenario
engine drives outages through `sink.set_link(up)`.

  ConsoleSink  - fast virtual-clock mode, no network
  MqttSink     - direct ThingsBoard publisher (MQTT, QoS 1, client timestamps);
                 readings made while disconnected are dropped
  SqliteStoreForwardSink is implemented in store_forward.py
"""
import json
import logging
from dataclasses import dataclass

log = logging.getLogger("LINK")


@dataclass
class Reading:
    node_id: str
    ts_ms: int           # acquisition time, Unix epoch milliseconds (UTC)
    values: dict         # telemetry keys exactly as ThingsBoard expects them
    state: str = ""

    def tb_payload(self) -> str:
        """ThingsBoard client-stamped form: {"ts": <ms>, "values": {...}}"""
        return json.dumps({"ts": self.ts_ms, "values": self.values})


class Sink:
    def submit(self, reading: Reading) -> None: ...
    def set_link(self, up: bool) -> None: ...
    def close(self) -> None: ...
    def stats(self) -> dict: return {}


class ConsoleSink(Sink):
    def __init__(self, node_id):
        self.node_id, self.up, self.sent, self.dropped = node_id, True, 0, 0

    def submit(self, reading):
        if self.up:
            self.sent += 1
        else:
            self.dropped += 1

    def set_link(self, up):
        if up != self.up:
            self.up = up
            log.warning("%s link %s (dry-run sink)", self.node_id, "UP" if up else "DOWN")

    def stats(self):
        return {"sent": self.sent, "dropped": self.dropped}


class MqttSink(Sink):
    def __init__(self, node_id, host, port, token, use_tls=True, ca_certs=None):
        import paho.mqtt.client as mqtt            # imported lazily: dry-run needs no paho
        self.node_id, self.up, self.connected = node_id, True, False
        self.topic = "v1/devices/me/telemetry"
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sim-{node_id}")
        self.c.username_pw_set(token)               # token as username, empty password
        if use_tls:
            self.c.tls_set(ca_certs=ca_certs)       # system CA store by default
        self.c.reconnect_delay_set(min_delay=1, max_delay=60)
        self.c.on_connect = self._on_connect
        self.c.on_disconnect = self._on_disconnect
        self.c.connect_async(host, port, keepalive=60)
        self.c.loop_start()

    def _on_connect(self, client, userdata, flags, rc, props=None):
        if rc.is_failure:
            kind = "AUTH FAILURE" if any(w in str(rc).lower() for w in ("password", "authorized")) \
                else "connect refused"
            log.error("%s %s: %s", self.node_id, kind, rc)
        else:
            self.connected = True
            log.info("%s MQTT connected", self.node_id)

    def _on_disconnect(self, client, userdata, flags, rc, props=None):
        self.connected = False
        log.warning("%s MQTT disconnected (%s)", self.node_id, rc)

    def submit(self, reading):
        if self.up and self.connected:
            self.c.publish(self.topic, reading.tb_payload(), qos=1)
        else:
            log.warning("%s reading ts=%d DROPPED (no store-and-forward in this sink)",
                        self.node_id, reading.ts_ms)

    def set_link(self, up):
        if up == self.up:
            return
        self.up = up
        if not up:
            self.c.disconnect()
        else:
            try:
                self.c.reconnect()
            except Exception as e:                  # noqa: BLE001
                log.error("%s reconnect failed: %s", self.node_id, e)

    def close(self):
        self.c.loop_stop()
        self.c.disconnect()
