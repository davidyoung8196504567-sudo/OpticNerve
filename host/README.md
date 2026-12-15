# host

Everything that runs on the test host (Windows, macOS or Linux) rather than on the QNX target. The scripts take the
target's address, ports and passwords from the command line, the environment or a settings file
([docs/SETTINGS.md](../docs/SETTINGS.md)).

| Folder | Contents |
|---|---|
| `tools/` | `opticnerve_deploy.py` (install, start, boot, stop and remove the agent and the DVFS manager on the target), `vnc_snapshot.py` and `vnc_input.py` (one frame, or input, over VNC), `vnc_latency.py`, `vnc_rate.py` and `agent_overhead.py` (measurements, [docs/OVERHEAD.md](../docs/OVERHEAD.md)), `hand.py` (the hand-like input model every test uses), `demo_panel.sh` and `launch_panel.sh` (start the panels over SSH), `pi_ssh.sh`, the settings readers `on_env.py` and `on_env.sh` with `opticnerve.env.example`, `codelab_sync.py` (copies the codelab to the QNX codelabs fork), and the video helpers |
| `demo/` | The OculiX tests in Java: `DemoTest` (the demo panel), `ObstacleCourse` (GTK 4's Widget Factory), `GtkDemoTest`, `LoginTest` and more; `run_watched.sh`, which runs a test with the on-target watcher armed; the watcher itself in `watcher/`; reference images in `ref/` |
| `ide-tests/` | The OculiX IDE tests of the demo video (`PowerBoost.sikuli`, `RaceTest.sikuli`) and `Template.sikuli` for new ones ([README](ide-tests/README.md)) |
| `dvfs_panel/` | The host's power panel for the Pi 5's DVFS manager (Python; Windows and Ubuntu) |
| `qemu/` | The QNX 8.0 QEMU target: launch script, virtual display and tunnel ([bring-up](../docs/QEMU_BRINGUP.md)) |
| `poc/` | The proof-of-concept demo's commands and desktop shortcuts on a Linux tester ([list](poc/README.md)) |
| `tests/` | `robustness.py`, the agent's network robustness tests (wrong passwords, a fifth client, 208 connections closed at every protocol state) |
| `spikes/` | OculiX probes for reading (`probe/`) and for input (`oculix_input/`), and early experiments |

The OculiX build the tests run with is QTB-11, from this repository's
[releases page](https://github.com/davidyoung8196504567-sudo/OpticNerve/releases/tag/qtb-11): one complete jar per
system, alone on the classpath.
