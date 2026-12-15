# Try OpticNerve without a Pi: the QNX 8.0 QEMU target

One page for running the agent and the demo test on QNX's QEMU quick-start image, on one Ubuntu 24.04 desktop.
It is the short path through [QEMU_BRINGUP.md](QEMU_BRINGUP.md), which keeps the full record (every host we used, what
failed, and why). Everything here runs on the Ubuntu host itself; no second machine is needed.

**What you need:** Ubuntu 24.04 on a desktop (GNOME on Xorg) with a Haswell-class or newer x86_64 processor (Intel
2013 or later, AMD Zen) and KVM, a QNX SDP 8.0 license, and the SDP with the package `quickstart.qemu` 0.5.0.00050
from the QNX Software Center. Our host: `tester`, an i5-9400 with Intel UHD Graphics 630.

**What it does not cover:** the DVFS manager and the power panel (they drive the Pi 5's firmware; a simulated firmware
for this guest is in [QEMU_BRINGUP.md, The same on tester](QEMU_BRINGUP.md#the-same-on-tester)), and the target's USB
mouse.

## 1. Host packages

```bash
sudo apt install qemu-system-x86 qemu-system-gui qemu-system-modules-opengl qemu-utils \
    libvirt-daemon-system libvirt-clients bridge-utils mesa-utils \
    git openjdk-21-jdk python-is-python3 python3-cryptography python3-pil
sudo usermod -aG kvm,libvirt "$USER"
sudo systemctl enable --now libvirtd.socket libvirtd
sudo mkdir -p /etc/qemu && echo 'allow virbr0' | sudo tee /etc/qemu/bridge.conf
sudo chmod u+s /usr/lib/qemu/qemu-bridge-helper  # lets QEMU join libvirt's network as you
```

Log out and in again, choosing "Ubuntu on Xorg" (the gear icon on the login screen), so that the groups apply and
QEMU's window can use OpenGL. `virsh -c qemu:///system net-list` shows the `default` network active (if not:
`sudo virsh net-start default`).

Undo: `sudo chmod u-s /usr/lib/qemu/qemu-bridge-helper`, `sudo rm -r /etc/qemu`, `sudo gpasswd -d $USER kvm` and
`libvirt`, and `sudo apt remove` the packages.

## 2. Unpack the image

```bash
mkdir -p ~/opticnerve-work/qemu-quickstart-20260902 && cd ~/opticnerve-work/qemu-quickstart-20260902
cat ~/qnx800/images/qemu/qnx_sdp8.0_qemu_quickstart_*.tar.gz.* | tar -xzf -
```

(Use your SDP's folder for `~/qnx800`.) Then open `qemu/output/disk-qemu.vmdk` in a text editor and add the line
`CID=6f707469` just above its `parentCID=ffffffff` line. Without it, QEMU rewrites that small descriptor each session
until, after about 20 boots, the guest gets an empty disk ([why](QEMU_BRINGUP.md#7-unpack-and-boot-the-qnx-image)).

## 3. Boot it

```bash
git clone https://github.com/davidyoung8196504567-sudo/OpticNerve.git ~/OpticNerve
cp ~/OpticNerve/host/qemu/qemu-run-tcg.sh ~/opticnerve-work/
cd ~/opticnerve-work
QEMU_ACCEL=kvm QEMU_GL=1 LIBGL_ALWAYS_SOFTWARE=0 QEMU_FULLSCREEN=0 \
    setsid nohup ./qemu-run-tcg.sh > qemu-quickstart-20260902/qemu/output/run-kvm.log 2>&1 < /dev/null &
virsh -c qemu:///system net-dhcp-leases default   # the guest's address, MAC 52:54:00:cf:bf:ed
```

A window opens with the image's own desktop at 1920 x 1080, with OpenGL drawn by your GPU (`LIBGL_ALWAYS_SOFTWARE=1`
draws it on the CPU instead). The guest has 4 CPUs, as the Pi 5 has. Its SSH answers about 40 s after boot; the users
and passwords are in its login banner and QNX's guide (we use `qnxuser`). Stop it: `sync` in the guest, then
`kill $(cat qemu-quickstart-20260902/qemu/output/qemu.pid)`.

Give the guest your SSH key first (`ssh-copy-id qnxuser@<guest>`): without one, the tools try a key and fail before
each password login, and after a few failures the guest's `sshd` refuses connections for a while.

## 4. Build, install and start the agent

```bash
cd ~/OpticNerve
source ~/qnx800/qnxsdp-env.sh
make -C agent ARCH=x86_64
export ON_HOST=<guest> ON_LOGIN_PASSWORD=<qnxuser's password on the guest> ON_VNC_PASSWORD=<8 characters you choose>
python host/tools/opticnerve_deploy.py install agent/build/x86_64/opticnerve
python host/tools/opticnerve_deploy.py start -logintimeout=0
python host/tools/opticnerve_deploy.py status
```

`status` prints `version 0.1.1` and `display 1920x1080`. `install` also copies the launcher panel from the same folder.
`boot on -logintimeout=0` instead of `start` makes the agent and the launcher panel start with the guest.

## 5. See it and run the demo test

```bash
python host/tools/vnc_snapshot.py $ON_HOST:5901 "$ON_VNC_PASSWORD" frame.png
scp agent/build/x86_64/demo_panel qnxuser@$ON_HOST:/data/home/qnxuser/
sh host/tools/demo_panel.sh start
java -cp oculixapi-5.0.0-qtb11-complete-lux-sha256-badc6210bfff.jar host/demo/DemoTest.java $ON_HOST "$ON_VNC_PASSWORD" demo-out
```

The OculiX jar is on the [qtb-11 release](https://github.com/davidyoung8196504567-sudo/OpticNerve/releases/tag/qtb-11).
Any VNC viewer on `<guest>:5901` shows the same screen. From here the
[codelab](codelab/opticnerve-oculix-qnx.md) applies as written, with the guest's address for the Pi's: its sections
"See the screen", "Run your first OculiX test", "Record a test in the OculiX IDE" and "Write a check of your own".

**Checked on `tester`, 2026-12-15:** the guest under KVM with the image's OpenGL Screen on the GPU, DemoTest run on
the host as above (OpenJDK 17, the QTB-11 Linux jar): all 6 checks passed in 10.4 s, both counts 0 pixels different
from the Pi's reference pictures.

**Run the tests where they can reach the guest's SSH.** Between steps DemoTest asks the agent, over SSH, to wait until
the screen has settled. From another machine through tester's VNC-only relay (QEMU_BRINGUP.md, step 9) it falls back
to a fixed pause, and there its last check failed in 2 runs of 2 (the panel's reset reached the screen after the check
looked), with the other 5 passing.

**Known on this target:** the network robustness test's check RB03 (the slowest full frame beside a stalled client,
under 2.0 s) failed 3 runs of 4 here, at 2.0 to 2.3 s, with every other check passing; it passes on the Pi.

## Undo

`python host/tools/opticnerve_deploy.py undo` takes the agent off the guest. Then stop the guest, `rm -r
~/opticnerve-work`, and undo step 1.
