#!/usr/bin/env python3
"""tb_delete_alarms.py - DELETE (not just clear) every stored alarm of node-1..3, to free the alarm quota.
    $env:TB_URL="https://thingsboard.cloud"; $env:TB_USERNAME="..."; $env:TB_PASSWORD="..."
    python tb_delete_alarms.py
Stop the simulator first, so no new alarms are created while this runs.
"""
import os
from tb_provision import TB
import config as C

def main():
    tb = TB(os.environ["TB_URL"]); tb.login(os.environ["TB_USERNAME"], os.environ["TB_PASSWORD"])
    total = 0
    for n in C.NODES:
        dev = tb.call("GET", f"/api/tenant/devices?deviceName={n.node_id}", ok404=True)
        if not dev:
            print("device not found:", n.node_id); continue
        did, ids = dev["id"]["id"], []
        page = 0
        while True:                                   # collect first, delete after (stable paging)
            r = tb.call("GET", f"/api/alarm/DEVICE/{did}?pageSize=100&page={page}&sortProperty=createdTime&sortOrder=DESC")
            ids += [a["id"]["id"] for a in r["data"]]
            if not r.get("hasNext"):
                break
            page += 1
        for aid in ids:
            tb.call("DELETE", f"/api/alarm/{aid}")
        print(f"{n.node_id}: deleted {len(ids)} alarms"); total += len(ids)
    print("done,", total, "alarms deleted")

if __name__ == "__main__":
    main()