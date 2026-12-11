#!/usr/bin/env python3
"""Stop our job the moment anyone else uses a GPU on this shared box.

Every few seconds: list GPU compute processes; a process owned by another user, a process whose owner cannot be
seen, or GPU memory in use beyond what our own processes hold (by more than --slack-mib) counts as someone else.
Then: write <root>/STOP (the trainer saves and stops at the next step), wait --grace-s, kill every process of
ours that runs from <root>/venv, and write <root>/STOPPED with the reason.
"""
import argparse
import getpass
import os
import subprocess
import time


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()


def owner(pid):
    return sh(f"ps -o user= -p {pid}") or "?"


def check(me, slack):
    gpus = {}
    for line in sh("nvidia-smi --query-gpu=uuid,index,memory.used --format=csv,noheader,nounits").splitlines():
        uuid, idx, used = [x.strip() for x in line.split(",")]
        gpus[uuid] = {"index": idx, "used": int(used), "ours": 0}
    foreign = []
    for line in sh("nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits").splitlines():
        if not line.strip():
            continue
        uuid, pid, mem = [x.strip() for x in line.split(",")]
        user = owner(pid)
        if user == me:
            if uuid in gpus:
                gpus[uuid]["ours"] += int(mem) if mem.isdigit() else 0
        else:
            foreign.append(f"gpu{gpus.get(uuid, {}).get('index', '?')} pid {pid} user {user} {mem}MiB")
    for g in gpus.values():
        if g["used"] - g["ours"] > slack:
            foreign.append(f"gpu{g['index']} {g['used'] - g['ours']}MiB in use not by us")
    return foreign


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/dev/shm/a2arl")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--slack-mib", type=int, default=1500)
    ap.add_argument("--grace-s", type=float, default=90.0)
    ap.add_argument("--container", default="a2arl")
    a = ap.parse_args()
    me = getpass.getuser()
    print(f"watchdog up as {me}", flush=True)
    while True:
        found = check(me, a.slack_mib)
        if found and check(me, a.slack_mib):  # seen twice in a row, so a transient reading does not stop us
            msg = "; ".join(found)
            print(f"{time.strftime('%H:%M:%S')} OTHER USER ON GPU: {msg}", flush=True)
            open(os.path.join(a.root, "STOP"), "w").write(msg + "\n")
            deadline = time.time() + a.grace_s
            while time.time() < deadline and sh(f"pgrep -u {me} -f 'grpo_run.py'"):
                time.sleep(2)
            subprocess.run(f"docker kill {a.container}", shell=True)
            open(os.path.join(a.root, "STOPPED"), "w").write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
            print("stopped our processes", flush=True)
            return
        if os.path.exists(os.path.join(a.root, "DONE")):
            print("job done, watchdog exits", flush=True)
            return
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
