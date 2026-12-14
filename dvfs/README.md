# dvfsmgr-rpi5 and the Pi 5 power panel

Sets the Raspberry Pi 5's ARM clock under QNX 8.0 among a table of levels, and shows it on a full-screen panel.

| Part | Where it runs | What it does |
|---|---|---|
| `dvfsmgr-rpi5` | the Pi (root) | Serves QNX's DVFS requests (`<hw/dvfs_api.h>`) on `/dev/dvfs` and a key-value status on `/dev/dvfs_ext`. Samples clock, measured clock, core voltage, temperature, throttle word and per-CPU load once a second; chooses a level; sets the clock through the firmware's mailbox tool (`/system/bin/vcmailbox`). |
| `dvfsmgr.sh` | the Pi (root) | `start`, `stop`, `restore`, `status`. Its guardian sets 1500 MHz and reads it back after any end of the manager, and kills a manager whose heartbeat stops for over 25 s; `stop` kills a manager that does not end in 10 s. A SIGTERM to the guardian, such as a shutdown's, ends the manager the same way, restores with at most three tries and ends the guardian, so that a reboot is not held up. Nothing starts the manager again but `start`, which is refused while a manager, a guardian or a restore (`dvfsmgr-rpi5 -r`) runs. |
| `dvfs_hold` | the Pi | A client: `-read [ext]`, `-status`, `-level N`, `-min N`, and `-serve` (line commands for the host panel). |
| `power_panel` | the Pi (Screen) | The power panel, full screen, for the monitor or a VNC viewer: clock (set and measured), core voltage, temperature, fan (read from `/dev/fan` by the panel itself), mode, throttle word, CPU load and a two-minute graph; a button for Auto and one for each level. A level set here is held by the panel and ends when it closes (the X in the title bar). |
| `race_panel` | the Pi (Screen) | A CPU race for the demo, full screen: a click on Start draws a Mandelbrot image on every CPU, with a timer, and shows DONE and the time taken. The work is fixed (`-iter N`), so the time follows the clock, which it shows from `/dev/dvfs_ext`. Not installed by `dvfs install`. |

## Behaviour

- **Levels.** `-l 2400,1500` (MHz, highest first; level 0 is the highest; up to five; at most 2400, and the lowest
  exactly 1500, the rate every fallback and every end uses). Default: 2400 and 1500.
- **Priority.** The manager runs FIFO at `-p` (default 64, the first privileged priority), above every unprivileged
  thread. `dvfsmgr.sh`'s guardian runs at 65, above the manager.
  Not covered (accepted): the firmware calls can wait while threads at priority 63 keep every CPU busy, so the cap,
  the samples and the guardian's restore wait for such a load to end; the firmware's own thermal throttling applies
  all the same. (Such a load holds up the rest of the system as well.) A load like that lasting long enough can end
  the manager (by the guardian's watchdog, or by its own exit for a firmware that does not answer); 1500 MHz is then
  restored once the load ends, and no manager runs until the next `start`.
- **Auto** (the default mode): the busiest CPU above 80 % goes to the highest level allowed; below 30 % for 2 s
  goes one level down. With no load input, Auto holds the lowest level.
- **A fixed level** is QNX's semi-automatic mode: `DVFS_DEVCTL_SET_MODE` with `DVFS_MODE_SEMI`, then
  `DVFS_DEVCTL_SET_PWR_LVL`. One client at a time controls it; others get `EBUSY`.
- **A minimum level** (`DVFS_DEVCTL_SET_MIN`) applies in Auto only.
- **Holds end with the open file.** When a controlling client closes `/dev/dvfs` (or exits), the mode returns to
  Auto; a client's minimum ends the same way.
- **Temperature cap.** Every level above the lowest is off from 70 °C and on again below 65 °C (`-t 70,65`; the
  off value is at most 75). An unknown temperature, a throttle bit set now, or three failed firmware calls in a row
  leave only the lowest level. With the firmware not answering and the rate not known to be 1500 MHz, or with
  1500 MHz wanted and still not reached after three of its sets in a row, the manager ends itself (exit 3), so that
  `dvfsmgr.sh` restores the rate. Not covered (accepted): a user of the `mbox` group who sets the clock above
  1500 MHz with `vcmailbox` directly, and again after each of the manager's next three sets of 1500 MHz, looks the
  same as a firmware whose sets do not take, and ends the manager that way.
- **Watchdog.** Each sample ends by writing its number to `/dev/shmem/dvfsmgr-rpi5.beat`. The guardian reads it every
  2 s; unchanged for over 25 s (the slowest healthy gap between samples is about 23 s: six firmware calls of up to
  about 3.2 s each, and one client request before the sample; `beat_gap_max_ms` in `/dev/dvfs_ext` is the largest
  seen), it kills the manager and restores 1500 MHz without waiting for its end. Not covered: a stall of the storage
  the programs and the log are on (`/data`), which blocks the guardian's restore as well.
- **Firmware calls** are `vcmailbox` processes, each recorded in `/dev/shmem/dvfsmgr-rpi5.calls` (root's, one line
  per slot, written whole in place by one write) before it is let run, so that a restore can end a call that an
  earlier manager left. A call that cannot be recorded is not run, except the 1500 MHz set and its reading.
- **The guardian's restore** tries every 5 s, 120 times, then every 60 s until it is confirmed, unless the guardian
  has had a SIGTERM: then it makes at most three more tries, 5 s apart, and the guardian ends (a shutdown sends SIGTERM to every
  process, and a reboot sets the clock from the firmware's boot settings anyway). Meanwhile `start`
  and `restore` are refused, and `stop` gives up after 60 s. To end a restore that is never confirmed (a firmware
  refusing 1500 MHz, a call that does not end), kill the guardian with `kill -KILL`, its process ID being in
  `/dev/shmem/dvfsmgr-guard.pid`; `start`, `restore` and `stop` wait for or refuse a restore it left
  (`dvfsmgr-rpi5 -r`) while it still runs, and the next `start` takes over the stale file. A restore is not
  confirmed, and no manager starts, either while root's record of calls (`/dev/shmem/dvfsmgr-rpi5.calls`) cannot be
  read; once no `vcmailbox` runs, removing that file as root ends this. A guardian's pid file left naming a live
  process that is no guardian (one `pidin` cannot report on) makes `start`, `restore` and `stop` refuse; once no
  `dvfsmgr.sh guard` runs, removing `/dev/shmem/dvfsmgr-guard.pid` as root ends this.
- **Manual mode** is refused with `ENOTSUP`. Notification pulses are not sent; both status texts carry what they
  would.

What our implementation does with the header's fields: `freq` in kHz, `volt` in microvolts, `temperature` in whole
°C (-1 when unknown), `cpuload[]` in percent (-1 when unknown), `pwrlevl` and `total_pwrlvl` as level index and count.

## Build and run

```sh
cd dvfs && make                      # with the SDP's environment set; output in build/aarch64le/
make host-test                       # the policy tests with a host C compiler
```

Install them on the Pi from the build host (`ON_LOGIN_PASSWORD` and the target's address as for the agent's
`opticnerve_deploy.py install`):

```sh
python host/tools/opticnerve_deploy.py dvfs install   # the five files to /data/opticnerve/dvfs/bin/, root, 755
python host/tools/opticnerve_deploy.py dvfs           # the manager's status
python host/tools/opticnerve_deploy.py dvfs undo      # stop it (back to 1500 MHz), remove the files and its log
```

`dvfs install` copies each file in as `.new` and renames it, so an open panel goes on with the program it started
with; it prints each file's SHA-256 for the record. It starts nothing, and while the manager runs it refuses to change
`dvfsmgr-rpi5` or `dvfsmgr.sh` (the guardian's restore and `stop` use them): stop the manager first. `boot on -dvfs`
starts the manager at every boot (see the agent's `boot on`). `dvfs undo` is refused while boot.sh does, and deletes
nothing unless the manager's stop succeeded.

On the Pi, with the files in `/data/opticnerve/dvfs/bin/`:

```sh
sudo sh /data/opticnerve/dvfs/bin/dvfsmgr.sh start        # or: start -l 2400,2000,1800,1500
/data/opticnerve/dvfs/bin/dvfs_hold -read ext
sudo sh /data/opticnerve/dvfs/bin/dvfsmgr.sh stop
```

The panel: `/data/opticnerve/dvfs/bin/power_panel [SECS]` as `qnxuser`, with the manager running.

Setting a level from the panel needs a target user in the `mbox` group (as `qnxuser` is on the quick-start image).

The race of the [demo video](https://youtu.be/HK4IZsvbVto), 1500 MHz against 2400 MHz: copy
`build/aarch64le/race_panel` to `qnxuser`'s home on the Pi and start it there over SSH, with the manager running:

```sh
./race_panel -iter 27000             # on our Pi 5 a race takes about 9.2 s at 1500 MHz and about 5.5 s at 2400 MHz
```

In the video the races take about 9.8 s and 6.2 s. Its `race_panel` was built by hand with `-std=c11`, before the
Makefile had the rule; with the Makefile's `-std=gnu11` the compiler fuses a multiply and an add into one instruction,
and the same work takes less time.

Hold a level first, from the host's power panel (`host/dvfs_panel/dvfs_panel.py`) or with `dvfs_hold -level N` in
another SSH session: in Auto the manager goes to the highest level by itself as soon as the race loads the CPUs.
Then click Start in a viewer, or run `host/ide-tests/RaceTest.sikuli`
([host/ide-tests/README.md](../host/ide-tests/README.md)), which clicks Start, waits for DONE and prints the time.
