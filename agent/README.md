# agent

The OpticNerve agent: one native C program, `opticnerve`, for QNX 8.0. It reads the display through the Screen API,
injects pointer and key input through Screen, serves both over VNC (RFB 3.8) on port 5901, and answers scripts on the
target through the resource manager `/dev/opticnerve`. The [main README](../README.md) describes what it does and how
to run it; the [codelab](../docs/codelab/opticnerve-oculix-qnx.md) walks through building and installing it.

| Folder | Contents |
|---|---|
| `core/` | The part with no QNX header, plain C11: the RFB protocol and VNC authentication (`on_core.c`, with our own DES in `on_des.c`), the client table, the per-client 64x64 tile marks, the schedule of captures and updates, and the target mouse's arithmetic (`on_mouse.c`) |
| `qnx/` | The QNX driver: `main.c` and `serve.c` (one thread on a dispatch loop: sockets, Screen's change signal, a timer and signals as pulses and select events), `device.c` (`/dev/opticnerve`), `mouse.c` (holding the target's USB mouse), `cli.c` (the subcommands: `status`, `wait`, `current`, `capture`, `pointer`, `mouse`, `stop`, `passwd`) |
| `tests/` | `core_test.c`, the core's tests: 345 checks, run on the target or on a desktop |
| `demo/` | The demo panel and the launcher panel, Screen applications for the target, with the Roboto glyphs they draw with |
| `spikes/` | Small programs that settled design questions on the target: `inject_probe.c` (input injection), `input_log.c` (what input arrives), `screen_probe.c` and `label_probe.c` (Screen windows and their placement) |

## Build

With the SDP's environment set (`source qnxsdp-env.sh`):

```
make                  # aarch64le (the Pi 5) and x86_64 (the QEMU target)
make ARCH=aarch64le   # one of them
```

The results go to `build/<arch>/`: `opticnerve`, `core_test`, `demo_panel` and `launch_panel`. Everything builds with
`-std=c11 -Wall -Wextra -Werror`.

The core's tests also build on a desktop, from the repository root:

```
cc -std=c11 -Wall -Wextra -O2 -Iagent/core -o core_test agent/tests/core_test.c agent/core/*.c && ./core_test
```
