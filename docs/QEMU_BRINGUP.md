# QEMU target bring-up on UBUNTU24

**To try OpticNerve on QEMU, start with the one-page [QEMU_QUICKSTART.md](QEMU_QUICKSTART.md).** This page is the full
record of how our QEMU hosts were set up, including the ones since retired.

How the QNX 8.0 QEMU target was brought up on UBUNTU24, step by step, as it was done on 2026-11-20. The aim is to run
the x86_64 build of the OpticNerve agent on a target that needs no board. Each step says what to run, how to check
it, and how to undo it. Every change is also recorded in [CONFIG_MANAGEMENT.md](CONFIG_MANAGEMENT.md) (row "QEMU
host: UBUNTU24").

**The QEMU target runs on the host `tester` (10.30.1.131) since 2026-12-13: [The same on tester](#the-same-on-tester),
at the end.** VMUbuntu24 is deleted (David, 2026-12-13); what this page says about it stays as the record of how it was
set up. `host/qemu/tunnel.sh` needs `ON_QEMU_HOST`, a host with an SSH server.

**UBUNTU24 is retired as a QEMU host (David, 2026-11-27).** The QEMU target then ran on VMUbuntu24 only ("The same
on VMUbuntu24" and "The image's OpenGL Screen on VMUbuntu24" below). Steps 1 to 10 stay as the record of how it was
done and as the base those sections build on. What they installed on UBUNTU24 is left there.

Source for the QEMU side: QNX's "Quick Start Target Image (QSTI) for QEMU Guide" (QNX Everywhere documentation,
pages updated 2026-09-24), which names Ubuntu 22.04 and 24.04 as hosts.

Times are the host's local time (EST, UTC-5).

## The host

| | |
|---|---|
| Machine | UBUNTU24, 10.30.1.132, Ubuntu 24.04 LTS, kernel 7.0.0-43-generic, AMD A8-4500M (4 cores, SVM), 15 GiB RAM |
| User | `tester`, in `sudo` |
| QNX SDP | `/home/tester/qnx805`, baseline SDP-BL-009 (SDP 8.0.5 release, the Pi 5 additions, and `quickstart.qemu` 0.5.0.00050 with `target.qemuvirt` 0.2.1.00087) |
| Desktop | GNOME on Xorg (X11), as the guide asks |

## 1. QNX packages (Software Center)

Installed by David in the Software Center GUI, then inventoried and recorded by the ON-Ubuntu24 session:
`quickstart.qemu` 0.5.0.00050 (4 packages) and `target.qemuvirt` 0.2.1.00087. This is baseline SDP-BL-009.

Check: `python3 sdp/check_sdp.py /home/tester/qnx805` prints `MATCHES THE BASELINE`.

## 2. Ubuntu packages (apt)

The guide's list for a first run is
`qemu-system qemu-utils qemu-user qemu-user-binfmt qemu-block-extra libvirt-daemon-system libvirt-clients
libguestfs-tools bridge-utils`. What was run (from `/var/log/apt/history.log`):

| Time | Command | Notes |
|---|---|---|
| 19:16 | `sudo apt install libvirt-clients libguestfs-tools` | pulls in `qemu-system-x86`, `qemu-system-gui`, `qemu-utils`, `qemu-block-extra` and `ovmf` as dependencies |
| 19:23 | `sudo apt install net-tools` | `ifconfig`, `netstat`; not needed by QEMU |
| 19:24 | `sudo apt install libvirt-daemon-system` | the libvirt daemon, the `default` network, and the `libvirt` group |
| 19:33 | `sudo apt install -y openssh-server` | not for QEMU: lets the Windows host's Claude session work on UBUNTU24 (step 6) |
| 19:55 | `sudo apt install bridge-utils` (1.7.1-1ubuntu2) | needed after all: the image's `runimage` and `check-net` scripts call `brctl show` to find `virbr0` |

Installed versions: QEMU 8.2.2 (`1:8.2.2+ds-0ubuntu1.18`), libvirt 10.0.0 (`10.0.0-2ubuntu8.19`), libguestfs-tools
`1:1.52.0-5ubuntu3`, OVMF `2024.02-2ubuntu0.10`.

Not installed from the guide's list: `qemu-system` (a metapackage for every architecture; only x86_64 is needed),
`qemu-user` and `qemu-user-binfmt` (for running foreign Linux binaries on the host). Add them if a later step asks
for them. The guide recommends QEMU 10 built from source;
we start with Ubuntu's 8.2.2.

Check: `qemu-system-x86_64 --version` prints 8.2.2.

Undo: `sudo apt remove libvirt-daemon-system libvirt-clients libguestfs-tools net-tools`, then `sudo apt autoremove`.

## 3. Groups, then log out and in

QEMU needs `/dev/kvm` (group `kvm`), and libvirt's tools need the `libvirt` group:

```
getent group kvm libvirt          # one line for each
sudo usermod -aG kvm,libvirt tester
```

If `usermod` says `group libvirt does not exist`, `libvirt-daemon-system` is not installed yet: its installation
creates the group. That happened here the first time, before the 19:24 install.

A group change applies from the next login only. Log out of the desktop and log in again (19:27 here), choosing
"Ubuntu on Xorg" on the login screen (the gear icon), since the QEMU window is an SDL window with OpenGL on X11.

Check, in a new terminal:

```
groups                     # includes kvm and libvirt
ls -l /dev/kvm             # crw-rw----+ root kvm
echo $XDG_SESSION_TYPE     # x11 (in a desktop terminal)
```

Undo: `sudo gpasswd -d tester libvirt` and `sudo gpasswd -d tester kvm`, then log out and in.

## 4. Start the libvirt daemon

After the install the units were enabled but not running, so `virsh` could not connect
(`Failed to connect socket to '/var/run/libvirt/libvirt-sock'`). Started at 19:36:58:

```
sudo systemctl enable --now libvirtd.socket libvirtd
```

Both start at boot from now on. Note that a plain `virsh` connects to the user's own session (`qemu:///session`),
which has no networks, so `virsh net-list --all` shows an empty list there. The `default` network belongs to the
system daemon:

```
virsh -c qemu:///system net-list --all
```

```
 Name      State    Autostart   Persistent
--------------------------------------------
 default   active   yes         yes
```

If `default` shows as inactive: `sudo virsh net-start default` and `sudo virsh net-autostart default`. Its bridge is
`virbr0`, 192.168.122.1/24, NAT to the LAN; `ip -br addr show virbr0` shows it `DOWN` until a guest is attached.

Undo: `sudo systemctl disable --now libvirtd libvirtd.socket`.

## 5. Let QEMU attach to virbr0 as tester

The guide starts QEMU with `-netdev bridge,br=virbr0`. Run as a normal user, QEMU attaches through
`qemu-bridge-helper`, which only allows bridges listed in `/etc/qemu/bridge.conf` and must run as root. Neither was
set up by the packages. Done at 19:40:

```
sudo mkdir -p /etc/qemu
echo "allow virbr0" | sudo tee /etc/qemu/bridge.conf
sudo chmod 644 /etc/qemu/bridge.conf
sudo chmod u+s /usr/lib/qemu/qemu-bridge-helper
```

Check:

```
cat /etc/qemu/bridge.conf                      # allow virbr0
ls -l /usr/lib/qemu/qemu-bridge-helper         # -rwsr-xr-x root root
```

`/etc/qemu/` did not exist before. A later upgrade of `qemu-system-common` may reset the setuid bit; check it after
upgrades.

Undo: `sudo chmod u-s /usr/lib/qemu/qemu-bridge-helper`, `sudo rm -r /etc/qemu`.

## 6. SSH server (for remote work)

`openssh-server` 9.6p1 (step 2) lets the Claude session on the Windows host log in as `tester` with a password over
the LAN. On Ubuntu 24.04 it is socket-activated: `ssh.socket` is enabled and starts `ssh.service` on the first
connection. The configuration is Ubuntu's default (password login on, root login with a password off); `ufw` is
inactive, so port 22 is open to the LAN.

Check: from another host, `ssh tester@10.30.1.132` asks for the password.

Undo: `sudo apt remove openssh-server`.

## 7. Unpack and boot the QNX image

Unpack outside the SDP (as for the Pi 5 image), with the commands of the package's own `unpack_qemu_image.sh`:

```
mkdir ~/opticnerve-work/qemu-quickstart-20260902 && cd ~/opticnerve-work/qemu-quickstart-20260902
cat ~/qnx805/images/qemu/qnx_sdp8.0_qemu_quickstart_20260902.tar.gz.* | tar -xzf -
```

This gives `qemu/` with `local/` (options and snippets) and `output/` (`ifs.bin`, `disk-qemu.vmdk` and the 48 GB
`disk-qemu` it points to). Everything is already built, so `mkqnximage --run` boots it without a build.

Give `disk-qemu.vmdk` a `CID=` line before its `parentCID=ffffffff` line, for example `CID=6f707469`. QEMU
writes a new CID into this 512-byte descriptor in every session that writes to the disk. With no `CID=` line it adds
a `parentCID=` line instead, and after about 20 sessions the extent line at the end is cut off: QEMU then gives the
guest an empty disk, the guest stops at "Mounting file systems" (`mount: Can't mount /boot (type qnx6)` in
`output/qemu.out`) and its window stays at "Booting from ROM...". Check after a session:
`grep -ac parentCID output/disk-qemu.vmdk` is 1 and the last line is `RW 99271161 FLAT "disk-qemu" 0`. A cut-off
descriptor can be written again with that line, since the data in `disk-qemu` is not touched.

Check the network setup first (it also prints what is missing):

```
cd qemu
TOOL_DIR=~/qnx805/host/common/mkqnximage MKQNXIMAGE_NOPROMPT=1 bash ~/qnx805/host/common/mkqnximage/qemu/check-net qemu-system-x86_64
echo $?      # 0
```

Boot. `--run=-h` sends the serial console to `output/qemu.out` and puts QEMU in the background; the display
(`-vga none -device virtio-vga-gl -display sdl,gl=on` from `output/build/qemu_options`) still opens a window on the
desktop. From a desktop terminal:

```
source ~/qnx805/qnxsdp-env.sh
mkqnximage --run=-h
mkqnximage --getip           # the guest's address on virbr0
mkqnximage --stop
```

From an SSH login the same needs `DISPLAY=:0 XAUTHORITY=/run/user/1000/gdm/Xauthority` (the desktop's X server);
`~/opticnerve-work/qemu-run.sh` does that.

**Host processor.** Use a host with a Haswell-class or newer x86_64 processor (Intel 2013 or later, AMD Zen) for
KVM. UBUNTU24's AMD A8-4500M (2012) is older: on it we boot the guest with QEMU's emulated CPU instead
(`-accel tcg -cpu Haswell-noTSX`, or `-cpu max`). The image's `qemu_options` asks for 8 CPUs (`-smp 8`); on a host
with fewer cores QEMU warns and goes on. Our `qemu-run-tcg.sh` gives the guest 4 CPUs, the Pi 5's count, since
2026-12-13 (before: the host's count). Screens that show each CPU, such as the power panel's load bars, then look the
same on both, and a test recorded on the guest replays on the Pi (David). `QEMU_SMP` overrides it.

**How we boot it on UBUNTU24:** `~/opticnerve-work/qemu-run-tcg.sh` (a copy of `host/qemu/qemu-run-tcg.sh`), the same QEMU arguments as `runimage` except
`-accel tcg,thread=multi -cpu Haswell-noTSX -smp 4`, with the serial console on a socket
(`~/opticnerve-work/qnx-serial.sock`, also logged to `output/qemu.out`) so that it can be used from scripts:

```
setsid nohup ~/opticnerve-work/qemu-run-tcg.sh > output/run-tcg.log 2>&1 < /dev/null &
virsh -c qemu:///system net-dhcp-leases default      # the guest, MAC 52:54:00:cf:bf:ed
kill $(cat output/qemu.pid)                           # stop
```

**With the host:** to start the guest whenever `tester` logs in to the host's desktop (the host's automatic login,
so at every boot of the host), copy `host/qemu/qemu-autostart.sh` to `~/opticnerve-work/` (next to
`qemu-run-tcg.sh`) and `host/qemu/opticnerve-qemu.desktop` to `~/.config/autostart/`. The script does nothing while
a guest runs. It boots the guest under KVM (`QEMU_ACCEL=kvm`, log `output/run-kvm.log`) when the host's `/dev/kvm`
can be opened, else with the emulated CPU (`output/run-tcg.log`): on VMUbuntu24, KVM since 2026-11-27 (the VM gets
AMD-V from VMware once the Windows hypervisor is off); there, a VM reboot brought the agent up 71 s after the reboot
command. Do not install it on UBUNTU24 as it is: that host has `/dev/kvm`, but its processor is too old for this image
under KVM. Undo: delete the two files.

The guest boots in under a minute and took 192.168.122.146 from libvirt's DHCP. Its users and passwords are in the
login banner and the QNX guide (we use `qnxuser`, which may `sudo`). `sshd` starts about 40 s after boot; before
that port 22 refuses. `vncserv` listens on 5900.

## 8. Screen on a virtual display

The image starts Screen with `graphics-virtio-virgl.conf`, the virtio GPU with 3D (virgl), for which the guide
asks for QEMU 10 and virglrenderer 1.1.1 built from source. UBUNTU24 runs the guest on the emulated CPU, with no GPU
we have set up for it, so there we run Screen on a virtual display in memory (VMUbuntu24 runs the image's OpenGL
Screen since 2026-11-27: [The image's OpenGL Screen on VMUbuntu24](#the-images-opengl-screen-on-vmubuntu24)): the
image's own `graphics-virtual-display.conf` (1280 x 768) at the Pi 5's 1920 x 1080 instead,
`host/qemu/graphics-virtual-1080.conf`.
At the Pi's size, `demo_panel` and the tests' positions and reference pictures are the same as on the Pi.
`host/qemu/guest_screen.sh` stops the agent and `demo_panel`, restarts Screen with that file and drops Screen's
privileges, as the image's startup does, then starts the image's window manager (`fullscreen-winmgr`, which takes
Alt+Tab and Alt+Tab+Del, so the agent's Q+N chord) and its launcher (`demolauncher`) again, since they were clients of
the Screen it replaced, and waits for the launcher's window so that our launcher panel opens over it. On the guest, with both files in `/data/home/qnxuser/qemu/`:

```
sudo sh /data/home/qnxuser/qemu/guest_screen.sh
```

Screen started this way does not survive a reboot of the guest; run the script again after each boot.

**At every boot of the guest**, with no step by hand: once the agent is installed (step 10), from the Windows host
with the tunnel up,

```
sh host/qemu/guest_boot.sh on          # off: undo
```

puts `guest_screen.sh` and its configuration in the guest's `/data/opticnerve/etc/` (as `screen.sh`) and runs
`opticnerve_deploy.py boot on -logintimeout=0`. The agent's `boot.sh` runs `etc/screen.sh` first when there is one,
then starts the agent and the launcher panel as on the Pi. Checked on VMUbuntu24 2026-11-27 with two reboots of the
VM, nothing touched: the agent served the 1920 x 1080 display about 80 s after the reboot command, with the launcher
panel on top, and DemoTest passed. `screen.sh` keeps the image's Screen instead when it came up with OpenGL
(`/dev/dri/card0` exists; below), and then only waits for the image's launcher, so that ours opens on top.

**What the virtual display cannot run:** it has no OpenGL, so the applications that need it do not start there:
the Developer Desktop (its compositor wants GL), Gears and Maze (`eglGetDisplay` finds no display). Their tiles on the
launcher panel start a process that ends at once. Terminal, Readme, the GTK4 demo, Widget Factory (below) and our demo panel draw without
GL and run. The GL applications need a GL-capable Screen, the image's virgl configuration (above).

**Widget Factory needs compiled GSettings schemas.** On the guest it exited about 3 s after its window opened, with
`GLib-GIO-ERROR: No GSettings schemas are installed on the system`; the guest has the schema sources in
`/usr/share/glib-2.0/schemas/` but no `gschemas.compiled` there. Compile them once, as root on the guest:

```sh
glib-compile-schemas /usr/share/glib-2.0/schemas
```

This writes `/usr/share/glib-2.0/schemas/gschemas.compiled` (79517 bytes, SHA-256 `a9e6d15c...`, the same as the Pi's
file); undo: delete it. Done on VMUbuntu24's guest 2026-11-27: Widget Factory opened from its tile and closed with its
own close button, back to our launcher panel.

**The key chord on the guest** (2026-11-27, after the window manager was added to `guest_screen.sh`): Q held, then N,
switched between our launcher panel and Terminal both ways; Q+N+X closed the app selected by the switch, as Alt+Tab+Del
does on the Pi. After an app closes, the window manager brings the image's launcher to the front; Q+N brings ours back.

A first try on 2026-11-20 20:24 at 1280 x 768, with the agent started by hand, already captured the demo panel
(cropped) and counted two clicks.

**The image's own virgl Screen, from a tester** (Julien, in [his comment of 2026-11-23](https://github.com/oculix-org/Oculix/discussions/505#discussioncomment-19821365)
on OculiX discussion #505): with QEMU 6.2 and KVM on Windows 10 (WSL2 with
nested virtualization), the image's `graphics-virtio-virgl.conf` Screen ran with software OpenGL (llvmpipe).
- At the default 1024 x 768, the agent captured the launcher.
- At 1920 x 1080 (`xres`/`yres` on `virtio-vga-gl`), Screen took 12 to 13 s to start, frames arrived seconds late,
  and DemoTest failed 4 of 6 checks in 31.4 s.
- On our virtual display instead (above), DemoTest passed 5 of 6 in 21.1 s on a 2017 dual-core Core i3; the failure
  was the OCR of the panel's old 5x7 font, since replaced by Roboto.

His tip, which we have not tried: on Windows 11, `nestedVirtualization=true` in `.wslconfig` gives WSL a `/dev/kvm`,
so the guest could run with KVM there instead of the emulated CPU.

## 9. Reach the guest from the Windows host

The guest's network (192.168.122.0/24) is NAT behind UBUNTU24, so the Windows host reaches it through an SSH tunnel
to UBUNTU24; nothing changes on either side. `host/qemu/tunnel.sh` forwards the guest's ports 22 and 5901 to the
same ports on 127.0.0.2, a second loopback address that Windows answers on without setup. With `ON_HOST=127.0.0.2`
the host tools then reach the guest as they reach the Pi, unchanged. From Git Bash on the Windows host:

```
ON_UBUNTU_PASSWORD=... sh host/qemu/tunnel.sh          # start, in the background
sh host/qemu/tunnel.sh stop
```

The forwards listen on 127.0.0.2 only, and the tunnel ends with its `ssh` process (or a reboot of either host).

**Since 2026-12-13, on `tester`, without a tunnel (David):** other hosts connect to `10.30.1.131:5901`
(`ON_HOST=10.30.1.131`, the guest's VNC password). `tester` runs no SSH server, so a user's systemd socket relays that
port to the guest: `host/qemu/opticnerve-qemu-vnc.socket` and `.service`, copied to `~/.config/systemd/user/`; how to
start and undo it is in the first file. It listens on IPv4 only (the host has public IPv6 addresses) and while `tester`
is logged in. The guest's SSH is not relayed, so the host tools that log in to the target do not work from elsewhere,
and the agent sees every such client as 192.168.122.1. Checked the same day: a login and a 1920 x 1080 frame through the
host's LAN address, and the server's greeting from the Pi (10.30.1.116).

## 10. The agent and DemoTest on the guest

From the Windows host, with the tunnel up, 2026-11-20 21:10 to 21:20 (`ON_LOGIN_PASSWORD` is the guest's `qnxuser`
password here, not the Pi's):

```
export ON_HOST=127.0.0.2 ON_LOGIN_PASSWORD=...
python host/tools/opticnerve_deploy.py install agent/build/x86_64/opticnerve
python host/tools/opticnerve_deploy.py start
scp agent/build/x86_64/demo_panel qnxuser@127.0.0.2:/data/home/qnxuser/
ssh qnxuser@127.0.0.2 'nohup ./demo_panel > demo.log 2>&1 < /dev/null &'
java -cp "$ON_TIGERVNC_JAR;$ON_OCULIX_JAR" host/demo/DemoTest.java 127.0.0.2 "$ON_VNC_PASSWORD" demo-out/qemu
```

The image has no `sha256sum`, so `opticnerve_deploy.py` checks the installed file with `openssl dgst -sha256`
there. Installed binary SHA-256 `4c5ee62a75b9a849e1ca0c39be5ef00d73dd1d5dd7e6f8d21010498be617e044`; the agent
reported `display 1 (1920x1080), port 5901`.

**DemoTest result: all 6 checks passed in 24.0 s** (connect; find RESET by image, score 1.0000; count 0 and count 3,
each with 0 pixels different from the Pi's reference pictures; LAMP green to red; typed text read back by OCR as
"HELLO PI 5"; the panel left as it started). So the x86_64 agent serves the screen and takes pointer and keyboard
input on the QEMU target as on the Pi 5.

The other suites (DesktopTest, GtkDemoTest, LoginTest, ObstacleCourse) need the image's desktop and applications,
which its startup brings up only together with the virgl Screen of step 8. Starting them on the virtual display has
not been tried yet.

## The same on VMUbuntu24

VMUbuntu24 (10.30.1.104), the VMware virtual machine on the Windows host that replaces UBUNTU24 (row "Linux build
host: VMUbuntu24" in [CONFIG_MANAGEMENT.md](CONFIG_MANAGEMENT.md)), was set up with the steps above on 2026-11-21,
over SSH from the Windows host:

- Step 1: the SDP at SDP-BL-009 already (`check_sdp.py` matches).
- Step 2: `sudo apt install qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients bridge-utils git`, the
  same versions as on UBUNTU24 (QEMU 8.2.2, libvirt 10.0.0, bridge-utils 1.7.1); OVMF came with them.
- Steps 3 to 5 as written (`usermod -aG kvm,libvirt tester`, `systemctl enable --now libvirtd.socket libvirtd`,
  `/etc/qemu/bridge.conf`, setuid bridge helper). The `default` network was active at once.
- Step 7: the image unpacked to `~/opticnerve-work/qemu-quickstart-20260902/` (the disk then 80 % full: 20 GB free of
  98 GB). The VM had no KVM then (VMware without nested virtualization, as the Windows hypervisor was on), so the
  guest ran with `host/qemu/qemu-run-tcg.sh` too, with 2 CPUs (`-smp` defaults to the host's count). It booted in
  about 40 s and took 192.168.122.146 again. Since 2026-11-27 the VM has KVM and 8 CPUs, and the guest runs the
  image's OpenGL Screen: [below](#the-images-opengl-screen-on-vmubuntu24).
- Steps 8 to 10 as written: `host/qemu/tunnel.sh` now reaches VMUbuntu24 by default (`ON_QEMU_HOST`), the agent
  (`4c5ee62a...`) reported `display 1 (1920x1080), port 5901`.

DemoTest (`demo_panel -nomarker`), from the Windows host: all 6 checks passed in a normal run, 14.4 s; in `-brief`
mode 10.6 s per run over 5 runs. For comparison, the same test on the Pi 5: 12.7 s and 6.2 s; on UBUNTU24's guest:
15.6 s and 12.1 s. (Measured before 2026-11-23, when the tests still jumped the pointer in `-brief` mode; since
then every run moves it the way a hand does, so runs take longer.)

The agent also builds on VMUbuntu24 (2026-11-21, `make -C agent` with `source ~/qnx805/qnxsdp-env.sh`, at commit ea74ca5): all six binaries (`opticnerve`, `demo_panel`, `core_test` for aarch64le and x86_64) are byte-identical to the Windows host's builds of the same sources, SHA-256 `5fdef8a0...` (aarch64le agent, the one on the Pi) and `4c5ee62a...` (x86_64 agent, the one in the QEMU guest).

## The image's OpenGL Screen on VMUbuntu24

The guest on VMUbuntu24 can run the image's own Screen (`graphics-virtio-virgl.conf`: the virtio GPU, OpenGL through
virglrenderer to the VM's GPU), so the GL applications run too: the Developer Desktop, Gears and Maze. It is started
on purpose, with `QEMU_GL=1` (step 4); the default, and what tests and recordings use, is the virtual display of
step 8 (since 2026-11-27, David). What it takes:

1. **KVM in the VM.** On the Windows host the hypervisor off (Hyper-V, Virtual Machine Platform, Windows Hypervisor
   Platform, Memory Integrity and VBS; WSL2 then no longer runs), and in VMware the VM's "Virtualize Intel VT-x/EPT or
   AMD-V/RVI" on. Check in the VM: `/dev/kvm` exists, `grep -c svm /proc/cpuinfo` (AMD) is not 0.
2. **GL in the VM.** VMware's "Accelerate 3D graphics" on (`mks.enable3d`). Check as `tester` on the desktop:
   `glxinfo -B` (package `mesa-utils`) names `SVGA3D`, not `llvmpipe`. Ubuntu's Mesa (25.2.8) is enough.
3. **QEMU 10.1.2 with virglrenderer 1.1.1**, as the QNX guide recommends, built into its own prefix
   `/opt/qemu-10.1.2` so the system's QEMU 8.2.2 stays as it is. (The system's QEMU 8.2.2 also runs this Screen with
   step 4; we use QEMU 10, as the guide does.) Build packages: `build-essential meson ninja-build pkg-config
   python3-venv python3-pip flex bison libglib2.0-dev libpixman-1-dev libepoxy-dev libdrm-dev libgbm-dev libsdl2-dev
   libx11-dev libslirp-dev libcap-ng-dev libattr1-dev zlib1g-dev libzstd-dev libaio-dev`. In
   `~/opticnerve-work/build/`:

   ```sh
   wget https://download.qemu.org/qemu-10.1.2.tar.xz https://download.qemu.org/qemu-10.1.2.tar.xz.sig
   gpg --keyserver hkps://keyserver.ubuntu.com --recv-keys CEACC9E15534EBABB82D3FA03353C9CEF108B584
   gpg --verify qemu-10.1.2.tar.xz.sig qemu-10.1.2.tar.xz          # Good signature from "Michael Roth ..."
   wget -O virglrenderer-1.1.1.tar.gz        https://gitlab.freedesktop.org/virgl/virglrenderer/-/archive/1.1.1/virglrenderer-1.1.1.tar.gz
   P=/opt/qemu-10.1.2
   tar xzf virglrenderer-1.1.1.tar.gz && cd virglrenderer-1.1.1
   meson setup build --prefix=$P --libdir=lib -Dbuildtype=release -Dvenus=false -Dvideo=false -Dtests=false
   ninja -C build && sudo ninja -C build install && cd ..
   tar xJf qemu-10.1.2.tar.xz && cd qemu-10.1.2
   PKG_CONFIG_PATH=$P/lib/pkgconfig ./configure --prefix=$P --target-list=x86_64-softmmu --enable-kvm        --enable-opengl --enable-sdl --enable-virglrenderer --enable-slirp --extra-ldflags="-Wl,-rpath,$P/lib"        --disable-docs                                                # the summary: VirGL support YES 1.1.1
   make -j8 && sudo make install
   sudo mkdir -p $P/etc/qemu && echo 'allow virbr0' | sudo tee $P/etc/qemu/bridge.conf
   sudo chmod u+s $P/libexec/qemu-bridge-helper     # this QEMU's own bridge helper and bridge.conf (step 5)
   ```

   Venus (Vulkan) is left out, so the LunarG Vulkan SDK is not needed. `ldd $P/bin/qemu-system-x86_64` shows
   `libvirglrenderer.so.1 => /opt/qemu-10.1.2/lib/...`.
4. **The run script's settings for this Screen** (`host/qemu/qemu-run-tcg.sh`): the guest CPU's physical address
   size 36 bits (`-cpu host,host-phys-bits=off,phys-bits=36`, always set; QEMU warns that it differs from the host's
   45 bits) and, with `QEMU_GL=1` only, the virtio GPU with OpenGL at 1920 x 1080
   (`-device virtio-vga-gl,xres=1920,yres=1080 -display sdl,gl=on`). Without `QEMU_GL=1` the guest gets a plain VGA
   card (`-vga std`) and no virtio GPU, so it has no `/dev/dri/card0` and `screen.sh` uses the virtual display.
   With `QEMU_GL=1`, QEMU's OpenGL renders on the VM's CPU with Mesa llvmpipe (`LIBGL_ALWAYS_SOFTWARE=1`, the default
   since 2026-11-29, David); `LIBGL_ALWAYS_SOFTWARE=0` renders on the VM's GPU (SVGA3D, step 2) instead. llvmpipe
   takes several of the VM's 8 cores while a GL application draws.
   A host can make this Screen its boot default in `~/opticnerve-work/qemu-autostart.env`, which `qemu-autostart.sh`
   reads: VMUbuntu24 has `QEMU_GL=${QEMU_GL-1}` there since 2026-11-29 (David), so QEMU's window shows the guest;
   `QEMU_GL=0 ~/opticnerve-work/qemu-autostart.sh` starts it on the virtual display instead.
   With `QEMU_GL=1` QEMU's window opens full screen (`-full-screen`; Ctrl+Alt+F leaves it): after a reboot of the
   guest the virtio GPU takes the window's size, and a window beside the desktop's panels is smaller than the
   1920 x 1080 the launcher panel needs.
   `QEMU_FULLSCREEN=0` opens a normal window instead; `tester` has it in `qemu-autostart.env` since 2026-12-13, so its
   desktop stays in reach when the guest starts at login. Started this way the guest still has 1920 x 1080 (QEMU scales
   the picture to the window); after a reboot inside the guest, stop QEMU and start it again.
   `qemu-autostart.sh` runs it under KVM with `QEMU_BIN=/opt/qemu-10.1.2/bin/qemu-system-x86_64` when that exists, and
   passes `QEMU_GL` on. To boot with this Screen once: sync in the guest, `kill $(cat output/qemu.pid)`, then on the
   VM's desktop (or with its `DISPLAY`) `QEMU_GL=1 ~/opticnerve-work/qemu-autostart.sh`. The emulated-CPU line (UBUNTU24)
   has the same two settings (`-cpu Haswell-noTSX,phys-bits=36`) and has not been run with them yet.
5. **The guest's `screen.sh`** (step 8, `guest_boot.sh on`) keeps this Screen when `/dev/dri/card0` exists.

**The first boot with this Screen** runs the image's first-start checks in a terminal window (setting the clock, then
its Python setup, some minutes) before its launcher; SSH to the guest answers only after them. They run once
(`/usr/etc/startup/first_startup_checks.lock`).

**Manual testing in the QEMU window.** With this Screen (`QEMU_GL=1`), QEMU's own window on VMUbuntu24's desktop shows the guest's
display (on the virtual display of step 8 it stays black), so the guest can be used by hand there with no VNC viewer:

- Keyboard and mouse there go to the guest's emulated keyboard and mouse, not through our agent: use the target's own
  keys (Alt+Tab, Alt+Tab+Del), not the viewer's Q+N chord. Click into the window to give it the keyboard (so GNOME
  does not take Alt+Tab); Ctrl+Alt+G lets go again, Ctrl+Alt+F toggles QEMU full screen.
- Neither OculiX nor the agent sees that input, so nothing done there is recorded; record tests through the OculiX
  viewer as before. Both can be open at once: they show the same screen.
- **At 1:1.** QEMU scales the guest's 1920 x 1080 down to fit its window, which on the VM's default desktop (it
  follows the VMware window, 1280 x 800 here) is smaller. For every pixel 1:1, either:
  - **VM desktop 1920 x 1080, QEMU full screen in it:** stop VMware Tools from setting the VM's resolution to the
    VMware window's size. On VMUbuntu24 (open-vm-tools 13, `vmwgfx`) Workstation's View > Autosize > Autofit Guest
    cannot be turned off; instead, in the VM's `/etc/vmware-tools/tools.conf` add

    ```ini
    [resolutionKMS]
    enable=false
    ```

    and `sudo systemctl restart open-vm-tools`. With that off, the desktop session's `resolutionSet` plugin (which
    stands aside only while `resolutionKMS` is on, and has no setting of its own) resizes the desktop at every login,
    so set it aside too:

    ```
    P=/usr/lib/x86_64-linux-gnu/open-vm-tools/plugins/vmusr/libresolutionSet.so
    sudo dpkg-divert --local --rename --divert $P.off-opticnerve --add $P
    ```

    (a package upgrade keeps it aside; undo: `sudo dpkg-divert --local --rename --remove $P`), then log out and in.
    Then in Ubuntu, Settings > Displays > Resolution 1920 x 1080 (60 Hz), Apply, Keep Changes (kept in
    `~/.config/monitors.xml`, so across reboots), and Ctrl+Alt+F in the QEMU window. The VMware window, or VMware
    full screen, must show the VM's 1920 x 1080 without scaling: View > Stretch Guest off. Any host monitor of 1920 x 1080 or more will do.
  - **VM desktop larger than 1920 x 1080**, e.g. VMware full screen on a 2560 x 1440 monitor, with VMware Tools
    following the window (the setting and the diversion above not made):
    the QEMU window then fits at 1920 x 1080 with the Ubuntu desktop around it. With Windows display scaling (150 %
    on the ROG's 2560 x 1440 panel), VMware's VM Settings > Display > "Automatically adjust user interface size in
    the virtual machine" may scale Ubuntu up and shrink the room again; turn it off if the window comes out scaled.

  Check from the VM: `xrandr | head -3` (the `current` size).

Checked 2026-11-27 with a reboot of the VM, nothing touched: QEMU 10.1.2 under KVM 30 s after the reboot command, the
agent 57 s after it, our launcher panel on top; from its tiles the Developer Desktop, Terminal, Gears and Maze opened.
**Undo:** `sudo rm -r /opt/qemu-10.1.2 ~/opticnerve-work/build`; the build packages with `apt remove`. The run script
then runs the system's QEMU 8.2.2, which brings up this Screen too (step 4); without step 4's settings the guest falls
back to the virtual display.

## The same on tester

The physical Ubuntu 24.04 host `tester` (10.30.1.131, i5-9400 with KVM, Intel UHD Graphics 630, GNOME on Xorg at
1920 x 1080), set up on 2026-12-13. The guest runs under KVM with the image's OpenGL Screen, and its OpenGL ES is drawn
by the host's GPU.

- **Steps 2 to 5** in one script, run by David with `sudo`: `qemu-system-x86 qemu-system-gui qemu-system-modules-opengl
  qemu-utils libvirt-daemon-system libvirt-clients bridge-utils mesa-utils` (QEMU 8.2.2, `1:8.2.2+ds-0ubuntu1.20`),
  the groups, libvirtd, `/etc/qemu/bridge.conf` and the setuid bridge helper. No new login was needed: the desktop
  session may open `/dev/kvm`. QEMU 10.1.2 is not built here; Ubuntu's runs this Screen. The script is
  `~/opticnerve-work/setup-qemu-host.sh`.
- **Step 7:** the image unpacked from `~/qnx805/images/qemu/` to `~/opticnerve-work/qemu-quickstart-20260902/`, the
  `CID=` line added, the empty parts of `disk-qemu` freed (`fallocate -d`: 4.9 GB on disk instead of 48).
- **OpenGL on the GPU:** `~/opticnerve-work/qemu-autostart.env` sets `QEMU_GL=${QEMU_GL-1}` and
  `export LIBGL_ALWAYS_SOFTWARE=${LIBGL_ALWAYS_SOFTWARE-0}`. Start: `~/opticnerve-work/qemu-autostart.sh`. Since
  2026-12-13 (David) it also starts when `tester` logs in to the desktop: `host/qemu/opticnerve-qemu.desktop` in
  `~/.config/autostart/` (undo: delete it there); seen through a real login the same day, after a power cut. Stop: `sync` in the guest, then
  `kill $(cat ~/opticnerve-work/qemu-quickstart-20260902/qemu/output/qemu.pid)`.
- **The guest** took 192.168.122.146 and is reached from this host without a tunnel: `ON_HOST=192.168.122.146`
  before the host tools. First add this host's SSH key to the guest's `~/.ssh/authorized_keys`: without it the tools
  try the key and fail before each password login, and after a few the guest's `sshd` (OpenSSH 10.3) closed every
  connection for a while (probably its penalty for failed logins).
- **Steps 8 and 10:** the x86_64 build of SDP 8.0.5 installed: `opticnerve` `cbee8a20`, `launch_panel` `ebf10bc3`,
  `demo_panel` `dd41e7ee` (in `/data/home/qnxuser/`); `guest_boot.sh on`.

Checked: Gears (`gles3-gears`), Maze and our demo panel opened from our launcher panel's tiles and were captured by the
agent at 1920 x 1080; Gears and Maze were moving. Load, from the host's `/proc/<qemu>/fdinfo` over 5 s each: the GPU's
render engine 1 % busy with the launcher panel alone and 17 % with Gears, QEMU's CPU 52 % and 148 % of one core. After
a reboot of the guest (`shutdown` in it) the agent answered 17 s after the command, with the launcher panel on top.
The power panel had no tile here at first, as the DVFS manager is the Pi 5's; since later that day it runs with a
simulated firmware (below).

**The SDP 8.0.6 build on this guest, 2026-12-13:** `opticnerve` `7e57748a`, `launch_panel` `226b5c6b` and `demo_panel`
`eb451a5b` installed and left there (the guest's image is still 8.0.5). `core_test` by hand: 345 checks, 0 failed.
`tests/regression/test_target.py` with `--pi`: 10 of 11 normal tests and all 5 watched ones passed; there is no mouse
to hold here, so that test had nothing to hold. Left out: `test_dvfs.py` (the Pi 5's firmware) and
`test_core_test_on_the_target` (it builds for aarch64le). The one failure is `test_robustness`, check RB03: the slowest
full frame beside a stalled client must come in under 2.0 s. It is not the 8.0.6 build: `robustness.py` run four times
with each build gave 2.28, 2.13, 1.99 and 2.04 s with 8.0.6, and 1.66, 2.01, 2.11 and 2.05 s with 8.0.5, so each failed
3 of 4; all its other checks passed in every run. On the Pi the test passes with both. Why full frames are slow here
has not been found (0.2 to 1.2 s for a single one, but under 0.12 s right after the test's 208 connections). The Java
tests have not been run on this guest.

**The power panel on this guest, with a simulated firmware (David, 2026-12-13)**, to record and check the panel's tests
without the Pi. The guest has no `vcmailbox`, so the DVFS manager is built to call `dvfs/tests/fakefw.c` instead, and
`dvfs/tests/fakefan.sh` adds a fan and a temperature that follow the clock. **All its values are simulated:** 2400 MHz
changes what the panel shows, not the guest's speed, so nothing recorded here says how fast or how warm a Pi is.

1. Build, in `dvfs/`, with the SDP's environment set (SDP 8.0.5 here; the Windows host's build was byte-identical):

   ```bash
   make ARCH=x86_64 all
   make ARCH=x86_64 fake FAKE_FW=/data/opticnerve/dvfs/fakefw/vcmailbox
   ```

   Put `power_panel`, `dvfs_hold` and `dvfs_core_test` from `build/x86_64/` and **`dvfsmgr-rpi5` from
   `build/x86_64/fake/`** in one folder. On `tester`: `~/opticnerve-work/builds/dvfs-x86_64-fake/install/`.
2. Install, with `ON_HOST` and `ON_SSH_HOST` set to the guest, never the Pi:
   `python3 host/tools/opticnerve_deploy.py dvfs install FOLDER`. Then copy `build/x86_64/fake/vcmailbox` and
   `dvfs/tests/fakefan.sh` to `/data/opticnerve/dvfs/fakefw/` on the guest, the folder and both files root's, mode 755
   (the manager runs `vcmailbox` as root).
3. The launcher runs the panel as `qnxuser`, and only root and group 523 (`mbox`, which the Pi's image has and this one
   lacks) may set a level. Without it the panel shows the values, but a click on a speed only gives "No DVFS Manager".
   As root on the guest:

   ```bash
   cp -p /system/etc/group /data/opticnerve/dvfs/group.before-mbox
   echo 'mbox::523:qnxuser' >> /system/etc/group
   ```

4. Start both, as root on the guest. **Neither starts at boot**, so do this again after every restart of the guest:

   ```bash
   sh /data/opticnerve/dvfs/bin/dvfsmgr.sh start -l 2400,2200,2000,1800,1500
   nohup sh /data/opticnerve/dvfs/fakefw/fakefan.sh > /data/var/log/fakefan.log 2>&1 < /dev/null &
   ```

   The first time, restart the launcher panel as well (`sh host/tools/launch_panel.sh stop`, then `start`), so that it
   shows the Power Panel tile.

Checked on 2026-12-13 through VNC, with the guest at 4 CPUs (4 load bars, as on the Pi): `dvfs_core_test` 90 of 90;
each speed button and Auto, 7 of 7 clicks, against `/dev/dvfs_ext`; the panel's X while holding 2400 MHz closes it and
the manager returns to Auto. At 2400 MHz the fan goes from 25 % to 80 % in 9 s and the temperature from 45 to 62 C in
about 36 s, and both come back in Auto, below the manager's limits. Known:

- LauncherTest's LP16 is for the Power Panel 2 tile, which is not installed here; this panel's is LP13
  (`-only="Power Panel"`). Its key chord closed the panel in 6 of 7 runs; in the other, and in the one run with
  Terminal, the window switcher did not appear. The cause has not been found. The panel's X worked each time.
- With 6 CPUs, before that restart, one of 17 clicks (2200 MHz) ended in Auto while another viewer was connected; not
  seen again.
- After a change the graph's clock line can have a short gap: the manager reports the clock as unknown until its next
  sample, up to 1 s later. A test should not compare the graph's area.
- A viewer left open through a restart of the guest stays on a dead connection of the relay (step 9): reopen it.

Undo, as root on the guest, in this order: end `fakefan.sh` with `kill` (it removes `/dev/fan` and its files), then
`cp -p /data/opticnerve/dvfs/group.before-mbox /system/etc/group`; then from the host
`opticnerve_deploy.py dvfs undo`, which stops the manager and deletes `/data/opticnerve/dvfs/`.

**Undo:** stop the guest, `rm -r ~/opticnerve-work`, then the undo of steps 2 to 5.
