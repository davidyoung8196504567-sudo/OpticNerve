# Security

**OpticNerve is a lab test tool.** It goes on a QNX 8.0 target for as long as its GUI is being tested, relays the
test tool's view and input to QNX Screen, and comes off again when testing is done. It is not meant for a production
image, and it is not hardened to be one.

## While it is installed

| What | How it is |
|---|---|
| The agent's user | `opticnerve serve` runs as **root**: it reads the display and injects input through Screen, registers `/dev/opticnerve`, and holds the target's USB mouse through io-hid |
| Network | VNC (RFB 3.8) on **port 5901, on every interface** |
| Login | VNC authentication only: a password of at most 8 characters, checked by DES challenge and response. The connection itself is **not encrypted** |
| On the target | `/dev/opticnerve` is readable by **any local user**: its status, and a capture of the screen to a file, without the VNC password. Input needs a VNC connection and the password. Stopping the agent, setting its password and switching the pointer arrow or the mouse hold need root |
| The launcher panel | runs as root too: a client with the VNC password can start the image's apps from it |
| QNX security policies | not used: the agent has no policy type of its own |
| The image's own `vncserv` | left running on port 5900 as the image starts it; OpticNerve does not change it |

In short: anyone who can reach port 5901 and knows the password can see the screen and drive the target, and a fault
in the agent would be a fault in a root process.

## How to use it safely

- **A test network.** Put the target on a closed lab network, or reach it only through the SSH tunnel
  (`host/qemu/tunnel.sh` does this for the QEMU target).
- **A password for the bench.** Give each bench its own VNC password (`ON_VNC_PASSWORD`), not one used elsewhere.
- **Take it off when done.** `python host/tools/opticnerve_deploy.py undo` stops the agent, takes out its start at
  boot, and deletes `/data/opticnerve/`, the one folder it lives in. The DVFS manager comes off with
  `opticnerve_deploy.py dvfs undo`.
- **Check a target is clean** before it leaves the lab:

  ```sh
  python host/tools/opticnerve_deploy.py status          # from the host: is the agent installed or running?
  netstat -an | grep 5901                                # on the target: nothing listens on 5901
  ls /data/opticnerve                                    # no such folder
  grep -n opticnerve /system/etc/startup/post_startup.sh # no start at boot
  ```

## It says that it is there

Since version 0.1.1 the agent writes one warning to the system log each time it starts, readable with root's
`slog2info`:

```
opticnerve.<pid>  agent*  0  OpticNerve test agent 0.1.1 is running as root and serving VNC on port 5901. It is a lab test tool: remove it before release (opticnerve_deploy.py undo); see docs/SECURITY.md
```

While the launcher panel is on the screen, its title bar names the agent, its version, the target's address and its
port. Nothing is drawn over applications: a test compares exact pixels, and a mark on the screen would be in every
frame it compares.

## If it were ever to go further

Not planned for a lab tool, and listed so that the gap is clear:

- a QNX security policy type for the agent, granting only the abilities it uses (Screen, io-hid, its path in the
  path space), enforced by the kernel;
- dropping from root to those abilities after start-up (`procmgr_ability()`), so that a fault in the protocol code
  is not a fault in a root process;
- an option to listen on one interface only;
- encryption, for example by serving only to the SSH tunnel.

Report a security problem at the repository's
[issues page](https://github.com/davidyoung8196504567-sudo/OpticNerve/issues), or to OpticNerveGithub@gmail.com.
