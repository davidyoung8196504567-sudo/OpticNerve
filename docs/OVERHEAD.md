# Overhead

What the OpticNerve agent costs the target it tests, measured on the Raspberry Pi 5 on 2026-12-15 with
`host/tools/agent_overhead.py`.

## Setup

- Raspberry Pi 5 (4 CPUs), the QNX 8.0 quick-start image, a 1920x1080 display, the demo panel showing
  (`agent/demo/demo_panel.c`, started with `host/tools/demo_panel.sh start`).
- Agent 0.1.1 (`opticnerve` `2fa1c407`): one thread, priority 10, round robin.
- The DVFS manager (`dvfs/`) running, its own thread at priority 64 FIFO, holding the clock at 1500 MHz, then
  2400 MHz, with `dvfs_hold -level N` for the whole round.
- The viewer on a Windows 11 host on the same wired LAN, raw encoding, 32 bits per pixel.

## Results

The agent's CPU time is its `utime` from `pidin times`, before and after each phase, over the phase's wall time, as a
share of **one** CPU (the Pi has four). The load is the DVFS manager's own per-CPU sample, averaged over the phase.

| Phase | What runs | 1500 MHz: agent | 2400 MHz: agent | Load per CPU, % (1500 / 2400 MHz) |
|---|---|---|---|---|
| Idle | No viewer, 60 s | 0.03 % | 0.02 % | 5,4,3,2 / 3,2,2,1 |
| One viewer, screen still | `vnc_rate.py`, 60 s: one full frame (8.3 MB), then one incremental request left waiting | 0.63 % | 0.50 % | 4,3,3,2 / 4,3,2,2 |
| One viewer driving the panel | `vnc_latency.py`, 20 rounds: the pointer moved like a hand (about 60 events a second), 41 clicks, 60 s | 23.4 % | 22.0 % | 13,15,12,10 / 11,13,10,9 |
| A test | OculiX `DemoTest` (QTB-11), 6 checks, all passed, about 17 s | 6.6 % | 6.3 % | 13,10,8,5 / 11,8,6,4 |

Time from a click's button release to the first update that shows its result, measured by `vnc_latency.py` with no
viewer in between: median 0.108 s (max 0.306 s) at 1500 MHz, median 0.100 s (max 0.134 s) at 2400 MHz; 41 of 41 shown.

**The DVFS manager's timing.** The manager reports the longest time one of its samples took (`tick_max_ms`) and the
longest gap between two of them (`beat_gap_max_ms`, nominally 1000 ms) since it started, in `/dev/dvfs_ext`. Over both
rounds `tick_max_ms` stayed at 206 and `beat_gap_max_ms` went from 1100 to 1115 once, during the first driving phase
(its watchdog acts at 25 s). The agent's work, at a lower priority, did not hold the manager up.

**Notes.**

- With no viewer the agent does nothing but wait; a viewer on a still screen costs only its first full frame, since
  the agent sends nothing until the screen changes.
- Driving the target is the expensive case: each pointer move and each click changes the screen, and the agent reads
  the changed tiles and sends them raw. Its share changed little with the clock (23.4 % at 1500 MHz, 22.0 % at
  2400 MHz); where the time goes was not measured.
- A test such as DemoTest moves the pointer straight to each target, so it costs much less than a hand-like pointer.
- One more run of DemoTest under `host/demo/run_watched.sh`, with the on-target watcher armed, passed with no incident.

## Measure it yourself

```sh
python host/tools/agent_overhead.py 60 --levels 4,0 --demotest <path to the OculiX jar>
```

It needs the agent and the DVFS manager installed (`opticnerve_deploy.py install`, `opticnerve_deploy.py dvfs
install`), SSH to the target with this host's key or `ON_LOGIN_PASSWORD`, and passwordless `sudo` for the login user
(for `pidin` of the agent, a root process). Without the DVFS manager, measure at the image's own clock by reading
`pidin -p <agent pid> times` before and after a run of `vnc_latency.py`.
