"""
simlog.py - structured console + file logging.

Format:  HH:MM:SS.mmm LEVEL CATEGORY message
Categories make state transitions easy to spot on screen:
  SYSTEM   start/stop, config          SCENARIO  timeline / manual actions
  STATE    node state machine changes  LINK      connectivity transitions
  THRESH   ground-truth threshold breach / clear (for alarm-delay metric)
  BUFFER   rows buffered / evicted    REPLAY   store-and-forward replay progress
  DATA     one line per generated reading
"""
import logging
import sys
from pathlib import Path

COLOURS = {"STATE": "\033[35m", "SCENARIO": "\033[36m", "LINK": "\033[34m",
           "THRESH": "\033[33m", "SYSTEM": "\033[37m", "DATA": "\033[90m",
           "BUFFER": "\033[33m", "REPLAY": "\033[32m"}
LEVEL_COL = {"WARNING": "\033[33m", "ERROR": "\033[31m", "CRITICAL": "\033[41m"}
RESET = "\033[0m"


class Fmt(logging.Formatter):
    def __init__(self, colour):
        super().__init__("%(asctime)s.%(msecs)03d %(levelname)-7s %(name)-8s %(message)s",
                         "%H:%M:%S")
        self.colour = colour

    def format(self, rec):
        s = super().format(rec)
        if self.colour:
            c = LEVEL_COL.get(rec.levelname) or COLOURS.get(rec.name, "")
            s = f"{c}{s}{RESET}" if c else s
        return s


def setup(log_dir: Path, run_id: str, colour=True, quiet_data=False) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()

    con = logging.StreamHandler(sys.stdout)
    con.setFormatter(Fmt(colour and sys.stdout.isatty()))
    if quiet_data:                      # hide DATA lines on screen, keep in file
        con.addFilter(lambda r: r.name != "DATA")
    root.addHandler(con)

    path = log_dir / f"sim_{run_id}.log"
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setFormatter(Fmt(False))
    root.addHandler(fh)
    return path
