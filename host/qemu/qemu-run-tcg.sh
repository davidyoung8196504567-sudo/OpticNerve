#!/bin/bash
# Boot the QNX QEMU quickstart guest with an emulated CPU (TCG), on a Linux host without usable KVM: UBUNTU24, whose
# processor is too old for this image under KVM (docs/QEMU_BRINGUP.md, step 7). QEMU_ACCEL=kvm boots it under KVM
# instead (-accel kvm -cpu host), for VMUbuntu24 since VMware passes AMD-V through to it (2026-11-27). The same
# arguments as mkqnximage's runimage script, except the accelerator, the CPU and the CPU count (QEMU_SMP, default 4:
# the Pi 5's, so that screens which show each CPU, like the power panel's load bars, look the same on both and a test
# recorded on the guest replays on the Pi; David, 2026-12-13. It was the host's count before) and the display. By default the guest gets a plain VGA card and no virtio GPU, so Screen runs on the
# 1920 x 1080 virtual display (guest_screen.sh, docs/QEMU_BRINGUP.md step 8), which tests and recordings use.
# QEMU_GL=1 gives it the image's OpenGL Screen (virgl) instead, for the GL apps only: a virtio GPU with OpenGL at the
# Pi 5's 1920 x 1080; it also needs the guest CPU's physical address size at 36 bits (64 GiB, ample for the guest's
# 4 GB) on VMUbuntu24, which is set either way. With QEMU_GL=1, QEMU's OpenGL renders on the host's CPU (Mesa llvmpipe,
# LIBGL_ALWAYS_SOFTWARE=1) unless LIBGL_ALWAYS_SOFTWARE is given: =0 uses the host's GPU (on VMUbuntu24 VMware's
# SVGA3D) instead (David, 2026-11-29). QEMU_BIN picks another QEMU (default: the system's
# qemu-system-x86_64), such as the QEMU 10.1.2 with virglrenderer 1.1.1 in /opt/qemu-10.1.2 on VMUbuntu24 (the
# system's QEMU 8.2.2 runs the OpenGL Screen too). The serial console goes to a socket (for scripts) and is logged to
# output/qemu.out; the QEMU window opens on the desktop (whichever display it is on).
#
#   on the host, from ~/opticnerve-work/:
#   setsid nohup ./qemu-run-tcg.sh > qemu-quickstart-20260902/qemu/output/run-tcg.log 2>&1 < /dev/null &
#   QEMU_ACCEL=kvm setsid nohup ./qemu-run-tcg.sh > ... &                  the same under KVM
#   QEMU_ACCEL=kvm QEMU_GL=1 setsid nohup ./qemu-run-tcg.sh > ... &        under KVM, with the OpenGL Screen
#   QEMU_ACCEL=kvm QEMU_GL=1 LIBGL_ALWAYS_SOFTWARE=0 setsid nohup ...      the same, rendered on the host's GPU
#   kill $(cat qemu-quickstart-20260902/qemu/output/qemu.pid)          stop
W=${ON_QEMU_WORK:-$HOME/opticnerve-work}   # the folder holding qemu-quickstart-20260902/ (tester's: /home/tester/opticnerve-work)
cd $W/qemu-quickstart-20260902/qemu || exit 1
# The desktop's display, as its gnome-shell has it (:0 or :1, depending on the boot)
D=$(tr '\0' '\n' < /proc/$(pgrep -u "$USER" -x gnome-shell | head -1)/environ 2>/dev/null | sed -n 's/^DISPLAY=//p')
export DISPLAY=${D:-:0} XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
rm -f output/qemu.out
if [ "$QEMU_ACCEL" = kvm ]; then A="-accel kvm -cpu host,host-phys-bits=off"
else A="-accel tcg,thread=multi -cpu Haswell-noTSX"; fi
# Full screen, so the window is the desktop's 1920 x 1080: a guest reboot takes the window's size as its display, and a
# window beside the desktop's panels (1854 x 1011 on VMUbuntu24) is too small for the launcher panel. Ctrl+Alt+F leaves it.
# QEMU_FULLSCREEN=0 opens a normal window instead, so the host's desktop stays in reach when the guest starts at login
# (tester, 2026-12-13). On a 1920 x 1080 desktop the picture is then scaled down a little; the guest still boots at
# 1920 x 1080, but after a reboot inside the guest, stop QEMU and start it again.
if [ "$QEMU_GL" = 1 ]; then G="-vga none -device virtio-vga-gl,xres=1920,yres=1080 -display sdl,gl=on"
    [ "${QEMU_FULLSCREEN:-1}" = 0 ] || G="$G -full-screen"
    export LIBGL_ALWAYS_SOFTWARE=${LIBGL_ALWAYS_SOFTWARE:-1}
else G="-vga std -display sdl"; fi
exec ${QEMU_BIN:-qemu-system-x86_64} $A,phys-bits=36 -smp ${QEMU_SMP:-4} -m 4G \
    -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
    -netdev bridge,br=virbr0,id=net0 -device virtio-net-pci,netdev=net0,mac=52:54:00:cf:bf:ed \
    -pidfile output/qemu.pid -kernel output/ifs.bin \
    -chardev socket,id=s0,path=$W/qnx-serial.sock,server=on,wait=off,logfile=output/qemu.out -serial chardev:s0 \
    -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \
    $G
