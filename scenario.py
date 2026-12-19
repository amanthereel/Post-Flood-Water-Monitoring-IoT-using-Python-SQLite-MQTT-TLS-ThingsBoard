"""
scenario.py - scripted, repeatable scenario timeline + manual command queue.

BOTH the JSON timeline and the interactive keyboard commands go through the
same `ScenarioRunner.apply()` method, so the demo never needs a code edit
(hard-coded triggers cap the Demonstration criterion at 'Developing').

Actions
  contamination    node?  severity   start a rainfall-triggered intrusion event
  supply_cut       node?             total supply interruption (flow -> 0)
  supply_restore   node?
  outage_start     node?             simulated cellular outage (link down)
  outage_end       node?
  end                                finish the run
`node` omitted  ==  all nodes.
"""
import json
import logging
import queue
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("SCENARIO")

ACTIONS = {"contamination", "supply_cut", "supply_restore",
           "outage_start", "outage_end", "end"}


@dataclass
class Step:
    at: float
    action: str
    node: str | None = None
    params: dict = field(default_factory=dict)


def load_scenario(name_or_path: str, base_dir: Path) -> tuple[str, list[Step]]:
    p = Path(name_or_path)
    if not p.exists():
        p = base_dir / "scenarios" / f"{name_or_path}.json"
    if not p.exists():
        raise FileNotFoundError(f"scenario '{name_or_path}' not found")
    doc = json.loads(p.read_text(encoding="utf-8"))
    steps = []
    for raw in doc["steps"]:
        raw = dict(raw)
        at, action, node = raw.pop("at"), raw.pop("action"), raw.pop("node", None)
        if action not in ACTIONS:
            raise ValueError(f"unknown action '{action}' in {p.name}")
        steps.append(Step(float(at), action, node, raw))
    steps.sort(key=lambda s: s.at)
    return doc.get("name", p.stem), steps


class ScenarioRunner:
    def __init__(self, steps, nodes: dict, sinks: dict):
        self.pending = list(steps)
        self.nodes, self.sinks = nodes, sinks      # node_id -> WaterNode / Sink
        self.manual = queue.Queue()                # filled by the keyboard thread
        self.finished = False

    # -- called every tick from the main loop ----------------------------------
    def poll(self, t):
        while self.pending and self.pending[0].at <= t:
            s = self.pending.pop(0)
            self.apply(t, s.action, s.node, s.params, source="timeline")
        while not self.manual.empty():
            action, node, params = self.manual.get()
            self.apply(t, action, node, params, source="manual")

    def _targets(self, node):
        if node is None:
            return list(self.nodes)
        if node not in self.nodes:
            log.warning("unknown node '%s' - ignored", node)
            return []
        return [node]

    def apply(self, t, action, node, params, source):
        tag = f"t={t:6.1f}s src={source}"
        if action == "end":
            log.info("%s ACTION end -> stopping run", tag)
            self.finished = True
            return
        for nid in self._targets(node):
            n, sink = self.nodes[nid], self.sinks[nid]
            if action == "contamination":
                sev = float(params.get("severity", 0.6))
                n.trigger_event(t, sev)
                log.warning("%s ACTION contamination node=%s severity=%.2f "
                            "(peak turbidity ~%.0f NTU)", tag, nid, sev, sev * 800)
            elif action == "supply_cut":
                n.set_supply(False)
                log.warning("%s ACTION supply_cut node=%s", tag, nid)
            elif action == "supply_restore":
                n.set_supply(True)
                log.info("%s ACTION supply_restore node=%s", tag, nid)
            elif action == "outage_start":
                log.warning("%s ACTION outage_start node=%s (link DOWN)", tag, nid)
                sink.set_link(False)
            elif action == "outage_end":
                log.info("%s ACTION outage_end node=%s (link UP)", tag, nid)
                sink.set_link(True)
            else:
                log.warning("unknown action '%s'", action)

    def command(self, action, node=None, **params):
        """Thread-safe entry point for manual commands."""
        self.manual.put((action, node, params))
