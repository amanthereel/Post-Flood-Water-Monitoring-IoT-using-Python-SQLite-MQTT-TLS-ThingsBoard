
import re
import sys
import matplotlib.pyplot as plt
from datetime import datetime

run_id = sys.argv[1]
log_file = f"logs/sim_{run_id}.log"

pattern_buffer = re.compile(
    r"(\d{2}:\d{2}:\d{2}\.\d{3}).*?"
    r"(node-\d) BUFFERED .*?depth=(\d+)/"
)

pattern_replay = re.compile(
    r"(\d{2}:\d{2}:\d{2}\.\d{3}).*?"
    r"(node-\d) REPLAY batch .*?remaining=(\d+)"
)

pattern_complete = re.compile(
    r"(\d{2}:\d{2}:\d{2}\.\d{3}).*?"
    r"(node-\d) REPLAY complete"
)

data = {}

with open(log_file, "r", encoding="utf-8") as f:
    for line in f:
        match = pattern_buffer.search(line)
        if match:
            time_str, node, depth = match.groups()
            data.setdefault(node, []).append(
                (time_str, int(depth))
            )
            continue

        match = pattern_replay.search(line)
        if match:
            time_str, node, remaining = match.groups()
            data.setdefault(node, []).append(
                (time_str, int(remaining))
            )
            continue

        match = pattern_complete.search(line)
        if match:
            time_str, node = match.groups()
            data.setdefault(node, []).append(
                (time_str, 0)
            )

def to_seconds(time_str):
    t = datetime.strptime(time_str, "%H:%M:%S.%f")
    return (
        t.hour * 3600
        + t.minute * 60
        + t.second
        + t.microsecond / 1_000_000
    )

plt.figure(figsize=(12, 6))

for node, points in sorted(data.items()):
    points.sort(key=lambda p: to_seconds(p[0]))

    times = [to_seconds(p[0]) for p in points]
    depths = [p[1] for p in points]

    start = min(times)
    elapsed = [t - start for t in times]

    plt.step(
        elapsed,
        depths,
        where="post",
        label=node
    )

plt.xlabel("Elapsed time (seconds)")
plt.ylabel("Buffer depth (messages)")
plt.title("JalSanket: Buffer Depth Over Time")
plt.legend()
plt.grid(True, alpha=0.3)
plt.tight_layout()

plt.savefig("buffer_depth_over_time.png", dpi=300)
plt.show()
