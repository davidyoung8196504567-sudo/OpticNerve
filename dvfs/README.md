# dvfsmgr-rpi5 and the Pi 5 power panel

Sets the Raspberry Pi 5's ARM clock under QNX 8.0 among a table of levels, and shows it from a host.

| Part | Where it runs | What it does |
|---|---|---|
| `dvfsmgr-rpi5` | the Pi (root) | Serves QNX's DVFS requests (`<hw/dvfs_api.h>`) on `/dev/dvfs` and a key-value status on `/dev/dvfs_ext`. Samples clock, measured clock, core voltage, temperature, throttle word, fan and per-CPU load once a second; chooses a level; sets the clock through the firmware's mailbox tool (`/system/bin/vcmailbox`). |
| `dvfsmgr.sh` | the Pi (root) | `start`, `stop`, `restore`, `status`. After any end of the manager it sets 1500 MHz. |
| `dvfs_hold` | the Pi | A client: `-read [ext]`, `-status`, `-level N`, `-min N`, and `-serve` (line commands for the host panel). |
| `host/dvfs_panel/dvfs_panel.py` | Windows, Ubuntu | The power panel: clock, voltage, temperature, fan, throttle, mode, CPU load and a two-minute graph; buttons for Auto and each level. `--sim` runs it against a simulated Pi. |

## Behaviour

- **Levels.** `-l 2400,1500` (MHz, highest first; level 0 is the highest; up to five). Default: 2400 and 1500.
- **Auto** (the default mode): the busiest CPU above 80 % goes to the highest level allowed; below 30 % for 2 s
  goes one level down. With no load input, Auto holds the lowest level.
- **A fixed level** is QNX's semi-automatic mode: `DVFS_DEVCTL_SET_MODE` with `DVFS_MODE_SEMI`, then
  `DVFS_DEVCTL_SET_PWR_LVL`. One client at a time controls it; others get `EBUSY`.
- **A minimum level** (`DVFS_DEVCTL_SET_MIN`) applies in Auto only.
- **Holds end with the open file.** When a controlling client closes `/dev/dvfs` (or exits), the mode returns to
  Auto; a client's minimum ends the same way.
- **Temperature cap.** Every level above the lowest is off from 70 °C and on again below 65 °C (`-t 70,65`; the
  off value is at most 75). An unknown temperature, a throttle bit set now, or three failed firmware calls in a row
  leave only the lowest level.
- **Manual mode** is refused with `ENOTSUP`. Notification pulses are not sent; both status texts carry what they
  would.

What our implementation does with the header's fields: `freq` in kHz, `volt` in microvolts, `temperature` in whole
°C (-1 when unknown), `cpuload[]` in percent (-1 when unknown), `pwrlevl` and `total_pwrlvl` as level index and count.

## Build and run

```sh
cd dvfs && make                      # with the SDP's environment set; output in build/aarch64le/
make host-test                       # the policy tests with a host C compiler
```

On the Pi, with the files in `/data/opticnerve/dvfs/bin/`:

```sh
sudo sh /data/opticnerve/dvfs/bin/dvfsmgr.sh start        # or: start -l 2400,2000,1800,1500
/data/opticnerve/dvfs/bin/dvfs_hold -read ext
sudo sh /data/opticnerve/dvfs/bin/dvfsmgr.sh stop
```

On the host:

```sh
python host/dvfs_panel/dvfs_panel.py --sim                # no Pi needed
python host/dvfs_panel/dvfs_panel.py --host 10.30.1.116   # SSH by key as qnxuser
```

Setting a level from the panel needs a target user in the `mbox` group (as `qnxuser` is on the quick-start image).
