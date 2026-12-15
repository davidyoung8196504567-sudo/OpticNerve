#!/usr/bin/env python3
"""Measure what the OpticNerve agent costs the target: its CPU time, and whether the DVFS manager's timing moves.

    python host/tools/agent_overhead.py [SECONDS] [--levels 4,0] [--demotest JAR]

For each DVFS level given (dvfs_hold -level N, held for the whole round; on the Pi 5's manager level 4 is 1500 MHz
and level 0 is 2400 MHz), with the demo panel showing (host/tools/demo_panel.sh):
  idle      no viewer, SECONDS seconds;
  viewer    one viewer that stays connected, the screen still (host/tools/vnc_rate.py, raw, SECONDS seconds);
  clicking  one viewer driving the demo panel like a hand (host/tools/vnc_latency.py, 20 rounds);
  demotest  the OculiX DemoTest on the panel (host/demo/DemoTest.java), when --demotest names the OculiX jar.
For each it prints the agent's CPU time over the wall time (utime from pidin, as a share of one CPU), the per-CPU
load the DVFS manager samples (/dev/dvfs_ext, averaged), the clock it measured, and the manager's tick_max_ms and
beat_gap_max_ms (the largest since it started) before and after. Needs SSH to the target with this host's key or
ON_LOGIN_PASSWORD (host/tools/pi_ssh.sh), passwordless sudo for qnxuser (pidin of a root process), and the DVFS
manager installed (opticnerve_deploy.py dvfs install). The target's address and passwords come from the settings
(host/tools/on_env.py). Changes nothing on the target but the clock while a level is held.
"""
import os, re, subprocess, sys, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "host", "tools"))
import on_env
on_env.load()

HOLD = "/data/opticnerve/dvfs/bin/dvfs_hold"


def ssh(cmd):
    r = subprocess.run(["bash", os.path.join(ROOT, "host/tools/pi_ssh.sh"), cmd], capture_output=True, text=True)
    return r.stdout.replace("\r", "")


def ext():
    return dict(l.split(" ", 1) for l in ssh(f"{HOLD} -read ext").splitlines() if " " in l)


def agent_pid():
    return ssh("/data/opticnerve/bin/opticnerve status | sed -n 's/^pid //p'").strip()


def utime(pid):
    out = ssh(f"sudo -n pidin -p {pid} times").splitlines()
    return float(out[-1].split()[-4])


class Sampler(threading.Thread):
    """Reads /dev/dvfs_ext every 3 s: per-CPU load and the measured clock."""
    def __init__(self):
        super().__init__(daemon=True)
        self.loads, self.hz, self.stop = [], [], threading.Event()

    def run(self):
        while not self.stop.wait(3):
            e = ext()
            if "load" in e:
                self.loads.append([int(x) for x in e["load"].split(",")])
                self.hz.append(int(e["measured_hz"]))


def measure(name, pid, action):
    e0, u0, t0 = ext(), utime(pid), time.monotonic()
    s = Sampler(); s.start()
    note = action()
    s.stop.set(); s.join()
    t1, u1, e1 = time.monotonic(), utime(pid), ext()
    wall = t1 - t0
    load = [round(sum(c) / len(c)) for c in zip(*s.loads)] if s.loads else []
    mhz = round(sum(s.hz) / len(s.hz) / 1e6) if s.hz else 0
    print(f"{name:9s} wall {wall:6.1f} s  agent cpu {u1 - u0:6.3f} s = {100 * (u1 - u0) / wall:5.2f} % of one CPU  "
          f"load/CPU {load}  clock {mhz} MHz  tick_max_ms {e0['tick_max_ms']}->{e1['tick_max_ms']}  "
          f"beat_gap_max_ms {e0['beat_gap_max_ms']}->{e1['beat_gap_max_ms']}  {note}", flush=True)


def run(args, keep=None):
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    lines = [l for l in (r.stdout + r.stderr).splitlines() if l.strip()]
    if keep:
        lines = [l for l in lines if re.search(keep, l)]
    return (" | ".join(lines[-3:]) + f" (exit {r.returncode})").strip()


def main():
    a = sys.argv[1:]
    secs = int(a[0]) if a and a[0].isdigit() else 60
    levels = [int(x) for x in a[a.index("--levels") + 1].split(",")] if "--levels" in a else [4, 0]
    jar = a[a.index("--demotest") + 1] if "--demotest" in a else None
    pid = agent_pid()
    print(f"agent pid {pid}: " + " ".join(ssh(f"sudo -n pidin -p {pid}").splitlines()[-1].split()[1:5]))
    rates = ext()["levels"].split(",")
    for level in levels:
        print(f"--- level {level} ({rates[level]} MHz), {time.strftime('%H:%M:%S')}")
        hold = subprocess.Popen(["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR",
                                 f"{os.environ.get('ON_LOGIN_USER', 'qnxuser')}@{on_env.ssh_host()}",
                                 f"{HOLD} -level {level}"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        time.sleep(5)
        run(["sh", "host/tools/demo_panel.sh", "start"])
        time.sleep(3)
        measure("idle", pid, lambda: time.sleep(secs) or "")
        measure("viewer", pid, lambda: run([sys.executable, "host/tools/vnc_rate.py", "-", "-", str(secs)],
                                           keep=r"^total"))
        measure("clicking", pid, lambda: run([sys.executable, "host/tools/vnc_latency.py", "-", "-", "20"],
                                             keep=r"^actions"))
        if jar:
            run(["sh", "host/tools/demo_panel.sh", "start"])
            time.sleep(3)
            measure("demotest", pid, lambda: run(["java", "-cp", jar, "host/demo/DemoTest.java", "-", "-",
                                                  "demo-out", "-brief"], keep=r"checks|PASS|FAIL"))
        hold.stdin.close(); hold.wait(10)
    run(["sh", "host/tools/demo_panel.sh", "stop"])


if __name__ == "__main__":
    main()
