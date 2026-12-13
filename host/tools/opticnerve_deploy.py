#!/usr/bin/env python3
"""Install, start, stop and remove the OpticNerve agent on the QNX target, and record each step.

    python host/tools/opticnerve_deploy.py install [BINARY]   copy the agent to /data/opticnerve/ and set its password
                                                              (and the launcher panel, launch_panel, when BINARY's
                                                              folder has one, with the OpticNerve mark and the power
                                                              panel tile's icon in share/)
    python host/tools/opticnerve_deploy.py start [OPTION...]  start `opticnerve serve` as root (port 5901), with
                                                              serve's options, e.g. -logintimeout=0 (no login limit)
    python host/tools/opticnerve_deploy.py boot on [OPTION...] start the agent at boot, with serve's options as for
                                                              start: adds two lines to the image's
                                                              /system/etc/startup/post_startup.sh (a backup kept as
                                                              post_startup.sh.orig-opticnerve) and writes
                                                              /data/opticnerve/etc/boot.sh; starts nothing now.
                                                              Each boot also writes a network log to
                                                              /data/opticnerve/var/netlog/ (the newest 20 kept), and
                                                              copies the system log there every 10 minutes.
                                                              -dvfs: also the DVFS manager, when installed, 120 s
                                                              after boot; -sd8 (with -dvfs): the next boot first
                                                              reads the clock for 90 s (SD8). boot on without -dvfs
                                                              takes the manager's start out again; both are refused
                                                              when the manager is not installed
    python host/tools/opticnerve_deploy.py boot off           no start at boot: takes the two lines out, deletes boot.sh
    python host/tools/opticnerve_deploy.py boot               say whether the agent starts at boot, and how
    python host/tools/opticnerve_deploy.py status             print the agent's status text
    python host/tools/opticnerve_deploy.py pointer [on|off]   show or switch the pointer arrow drawn for viewers
    python host/tools/opticnerve_deploy.py mouse [on|off]     show or switch whether the agent may hold the target's
                                                              own mouse while a viewer that gets the arrow is connected
    python host/tools/opticnerve_deploy.py stop               stop the agent (opticnerve stop, as root)
    python host/tools/opticnerve_deploy.py undo               stop the agent, boot off, and delete /data/opticnerve/
                                                              (but its dvfs/: the DVFS manager, see dvfs undo)
    python host/tools/opticnerve_deploy.py dvfs install [FOLDER]
                                                              copy the Pi 5 DVFS manager to /data/opticnerve/dvfs/bin/:
                                                              dvfsmgr-rpi5, dvfs_hold, power_panel and dvfs_core_test
                                                              from FOLDER (default dvfs/build/aarch64le), and
                                                              dvfs/qnx/dvfsmgr.sh; starts nothing. While the manager
                                                              runs, refused when dvfsmgr-rpi5 or dvfsmgr.sh would change
                                                              (stop it first); the panels and dvfs_hold may change
    python host/tools/opticnerve_deploy.py dvfs               print the DVFS manager's status (dvfsmgr.sh status)
    python host/tools/opticnerve_deploy.py dvfs undo          stop the manager (the clock back to 1500 MHz), end the
                                                              power panels, delete /data/opticnerve/dvfs/ and its logs;
                                                              refused while boot.sh starts it (boot on without -dvfs)
                                                              or this boot's start is pending; deletes nothing when the
                                                              stop fails or a manager still serves /dev/dvfs

BINARY defaults to agent/build/aarch64le/opticnerve (make in agent/); the DVFS manager's FOLDER is make's in dvfs/. Everything on the target lives in one folder,
/data/opticnerve/ (bin/, etc/, var/, share/); nothing else on the target is changed (with `boot on`: two lines in
the image's post_startup.sh, and its backup; with -dvfs, at boot, a flag in /dev/shmem and the DVFS manager's log
lines; with -sd8, dvfs/sd8 until the next boot, and dvfs/sd8-stop while SD8 ends), and `vncserv` is not touched.
Each step prints what it changed and the SHA-256 of each file it put there, for the record in
docs/CONFIG_MANAGEMENT.md.

Settings, from the environment or the settings file (host/tools/on_env.py): ON_LOGIN_PASSWORD (the target's login
password, also used for sudo), ON_VNC_PASSWORD (the password our server will ask for), ON_SSH_HOST (default ON_HOST,
10.30.1.116), ON_SSH_PORT (default 22), ON_LOGIN_USER (default qnxuser), ON_AGENT_POINTER (0: `start` starts the
agent with the pointer arrow off, -nopointer; default 1, on), ON_AGENT_MOUSE (0: `start` starts it with the mouse
switch off, -nomouse; default 1, on). Switching either on a running agent needs root, so `pointer` and `mouse` run
it with sudo. Passwords go to the target on SSH's standard input only, never on a command line. Needs bash, ssh and scp on PATH.
"""
import hashlib, os, re, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "host" / "tools"
sys.path.insert(0, str(TOOLS))
import on_env
on_env.load()
DEST = "/data/opticnerve"
HOST = on_env.ssh_host()
PORT = os.environ["ON_SSH_PORT"]
USER = os.environ["ON_LOGIN_USER"]
STAGE = f"/data/home/{USER}/.opticnerve-stage"   # not /tmp: the image tidies /tmp


def remote(script, check=True, timeout=120):
    """Runs a script on the target through pi_ssh.sh; `rs CMD` runs CMD as root. Returns its output."""
    r = subprocess.run(["bash", str(TOOLS / "pi_ssh.sh"), script], capture_output=True, text=True, timeout=timeout)
    out = (r.stdout + r.stderr).strip()
    if check and r.returncode:
        sys.exit(f"target step failed (exit {r.returncode}):\n{out}")
    return out


def copy(local, remote_path):
    env = dict(os.environ, SSH_ASKPASS=str(TOOLS / "pi_askpass.sh"), SSH_ASKPASS_REQUIRE="force", DISPLAY="x")
    r = subprocess.run(["scp", "-q", "-o", "PubkeyAuthentication=no", "-o", "ConnectTimeout=10", "-P", PORT,
                        str(local), f"{USER}@{HOST}:{remote_path}"], env=env, capture_output=True, text=True, timeout=120)
    if r.returncode:
        sys.exit(f"copy failed: {r.stderr.strip()}")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# Ends a running launcher panel and waits until its file can be written. On the Pi the file stays "Resource busy" for 0.5
# to 1.5 s after the process has gone (measured 2026-12-13), so the file is tried too: opened to append, nothing
# written. Run before install changes any file, so a panel that stays leaves the installation as it was.
END_PANEL = f"""rs slay -f launch_panel >/dev/null 2>&1 || true
        i=0
        until ! rs pidin -f n | grep -q launch_panel &&
            rs sh -c '[ ! -e {DEST}/bin/launch_panel ] || true >> {DEST}/bin/launch_panel' 2>/dev/null; do
            [ $i -lt 10 ] || {{ echo 'the launcher panel still runs, or its file is busy, after 10 s: nothing installed'; exit 1; }}
            sleep 1
            i=$((i + 1))
        done"""


def install(binary):
    binary = Path(binary)
    if not binary.is_file():
        sys.exit(f"no binary at {binary}: build it with make in agent/")
    pw = os.environ.get("ON_VNC_PASSWORD")
    if not pw or "'" in pw or "\n" in pw:
        sys.exit("set ON_VNC_PASSWORD (without quotes or newlines)")
    want = sha256(binary)
    panel = binary.parent / "launch_panel"   # the launcher panel, from the same build, when there is one
    icon = ROOT / "agent" / "demo" / "opticnerve_mark.png"   # its title bar's mark and demo panel tile's icon
    picon = ROOT / "agent" / "demo" / "power_panel_icon.png"   # the power panel tile's icon
    for i in (icon, picon):
        if panel.is_file() and not i.is_file():
            sys.exit(f"no icon at {i}")
    remote(f"mkdir -p {STAGE} && chmod 700 {STAGE}")
    copy(binary, f"{STAGE}/opticnerve")
    if panel.is_file():
        copy(panel, f"{STAGE}/launch_panel")
        copy(icon, f"{STAGE}/opticnerve_mark.png")
        copy(picon, f"{STAGE}/power_panel_icon.png")
    PANEL = f"""rs cp {STAGE}/launch_panel {DEST}/bin/launch_panel
        rs chown root:root {DEST}/bin/launch_panel
        rs chmod 755 {DEST}/bin/launch_panel
        rs mkdir -p {DEST}/share
        rs cp {STAGE}/opticnerve_mark.png {DEST}/share/opticnerve_mark.png
        rs chown root:root {DEST}/share/opticnerve_mark.png
        rs chmod 644 {DEST}/share/opticnerve_mark.png
        rs cp {STAGE}/power_panel_icon.png {DEST}/share/power_panel_icon.png
        rs chown root:root {DEST}/share/power_panel_icon.png
        rs chmod 644 {DEST}/share/power_panel_icon.png""" if panel.is_file() else ""
    out = remote(f"""
        set -e
        {END_PANEL if panel.is_file() else ""}
        rs mkdir -p {DEST}/bin {DEST}/etc {DEST}/var
        rs cp {STAGE}/opticnerve {DEST}/bin/opticnerve
        rs chown root:root {DEST}/bin/opticnerve
        rs chmod 755 {DEST}/bin/opticnerve
        {PANEL}
        umask 077
        printf '%s\\n' '{pw}' > {STAGE}/pw
        rs sh -c '{DEST}/bin/opticnerve passwd -passfile={DEST}/etc/vncpasswd < {STAGE}/pw'
        rm -rf {STAGE}
        rs chmod 600 {DEST}/etc/vncpasswd
        sha256sum {DEST}/bin/opticnerve 2>/dev/null || openssl dgst -sha256 -r {DEST}/bin/opticnerve   # QEMU image: no sha256sum
        ls -l {DEST}/bin/opticnerve {DEST}/etc/vncpasswd 2>&1 || rs ls -l {DEST}/etc/vncpasswd
    """)
    got = out.split("\n")[0].split()[0] if out else ""
    if got != want:
        sys.exit(f"installed file differs: want {want}, target has {got!r}\n{out}")
    print(f"installed {DEST}/bin/opticnerve (root, 755), SHA-256 {want}")
    if panel.is_file():
        p_want = sha256(panel)
        p_got = remote(f"sha256sum {DEST}/bin/launch_panel 2>/dev/null || openssl dgst -sha256 -r {DEST}/bin/launch_panel")
        p_got = p_got.split()[0] if p_got else ""
        if p_got != p_want:
            sys.exit(f"installed launch_panel differs: want {p_want}, target has {p_got!r}")
        print(f"installed {DEST}/bin/launch_panel (root, 755), SHA-256 {p_want}")
        for i in (icon, picon):
            i_want = sha256(i)
            i_got = remote(f"sha256sum {DEST}/share/{i.name} 2>/dev/null || openssl dgst -sha256 -r {DEST}/share/{i.name}")
            i_got = i_got.split()[0] if i_got else ""
            if i_got != i_want:
                sys.exit(f"installed {i.name} differs: want {i_want}, target has {i_got!r}")
            print(f"installed {DEST}/share/{i.name} (root, 644), SHA-256 {i_want}")
    print(f"password file {DEST}/etc/vncpasswd (root, 600); its content is not recorded")
    print(f"undo: python host/tools/opticnerve_deploy.py undo")


def serve_options(options):
    """serve's options from the command line and ON_AGENT_POINTER / ON_AGENT_MOUSE, as " -a -b" (checked)."""
    for o in options:   # serve's own options only; -foreground would block this step, -passfile is set here
        if not re.fullmatch(r"-(display|port|holdoff|logintimeout)=[0-9]{1,6}|-v|-nopointer|-nomouse|-nochord", o):
            sys.exit(f"not a serve option: {o!r} (-display=N -port=P -holdoff=MS -logintimeout=S -nopointer "
                     f"-nomouse -nochord -v)")
    for name, opt in (("ON_AGENT_POINTER", "-nopointer"), ("ON_AGENT_MOUSE", "-nomouse")):
        value = os.environ.get(name) or "1"   # empty means unset, as in on_env
        if value not in ("0", "1"):
            sys.exit(f"{name} must be 0 or 1, not {value!r}")
        if value == "0" and opt not in options:
            options = list(options) + [opt]
    return "".join(" " + o for o in options)


def start(options):
    opts = serve_options(options)
    print(f"serve -passfile={DEST}/etc/vncpasswd{opts}")
    out = remote(f"""
        test -x {DEST}/bin/opticnerve || {{ echo 'not installed'; exit 1; }}
        rs sh -c '{DEST}/bin/opticnerve serve -passfile={DEST}/etc/vncpasswd{opts} < /dev/null > /dev/null 2>> {DEST}/var/serve.log'
        sleep 1
        {DEST}/bin/opticnerve status | head -4
    """)
    print(out)


# Start at boot: the image starts its services from POST as root, after Screen is up. `boot on` adds HOOK's two lines
# before its last step (a backup kept as POST_BACKUP) and writes BOOT, which starts the agent with the options given;
# `boot off` takes the two lines out again (marked by HOOK_MARK) and deletes BOOT. While /data/opticnerve is gone the
# line does nothing.
POST = "/system/etc/startup/post_startup.sh"
POST_BACKUP = f"{POST}.orig-opticnerve"
BOOT = f"{DEST}/etc/boot.sh"
SCREEN_SH = f"{DEST}/etc/screen.sh"   # run by BOOT first when present (host/qemu/guest_boot.sh puts one there)
DVFS = f"{DEST}/dvfs"   # the DVFS manager's own install (docs/CONFIG_MANAGEMENT.md), not this script's
DVFS_LOG, SD8_LOG = "/data/var/log/dvfsmgr.log", "/data/var/log/dvfs-sd8.log"
DVFS_BOOT = "/dev/shmem/opticnerve-dvfs-boot"   # this boot's start of the manager: pending, done, or marked
# The manager is started with the PATH it is tested with (rs: /usr/bin first, so sh is bash, and on and pidin are
# /usr/bin's): at boot, /proc/boot first makes sh ksh, under which dvfsmgr.sh up to dcf1532 did not know its own
# guardian (measured 2026-12-07: its arguments read "dvfsmgr.sh dvfsmgr.sh"; fixed in d620a8d, test_dvfs DK).
# Kept as a second safeguard. env looks sh up in that PATH.
DVFS_START_ENV = "env PATH=/usr/bin:/proc/boot:/system/bin"
DVFS_LEVELS = "2400,2200,2000,1800,1500"   # the levels the boot start gives the manager (David, 2026-12-08)
SD8_STOP = f"{DVFS}/sd8-stop"   # the end of the 120 s wait: SD8 stops reading (root's folder, not /dev/shmem)
NETLOG, NETLOG_KEEP, SYSLOG_KEEP = f"{DEST}/var/netlog", 20, 5   # boot.sh's network log and system log copy, per boot
HOOK_MARK = "# OpticNerve agent at boot"
HOOK = f"{HOOK_MARK} (host/tools/opticnerve_deploy.py boot on|off)\\n[ -x {BOOT} ] && {BOOT} &\\n"


def flag_clear():
    """Shell: removes anything at DVFS_BOOT but root's regular file (a link, a FIFO, a folder: /dev/shmem is writable
    by anyone)."""
    f = DVFS_BOOT
    return f"if [ -h {f} ] || {{ [ -e {f} ] && ! {{ [ -f {f} ] && [ -O {f} ]; }}; }}; then rm -rf {f}; fi"


def netlog_block():
    """boot.sh's network log (David, 2026-12-13): the Pi has come up without a usable network after a restart, and the
    system log is in memory only, so the power cycle that mends it also loses the evidence."""
    return (
        f"# The network log: one file per boot in {NETLOG}/, numbered (the clock may still be at 1970), the\n"
        f"# newest {NETLOG_KEEP} kept, readable by root only. It holds the start order (slm) saved at once, before newer lines\n"
        "# push it out of slogger2's memory, then 60 s and 300 s after this script starts the network's state, its\n"
        "# counters and the Ethernet's reset pin (GPIO 32) and interrupt (RP1 6). It only reads, and pings the\n"
        "# gateway. In the background; a command that has not ended after 10 s (io-sock not answering) is left behind\n"
        "# and the log says so. Then, every 10 minutes, the whole system log is copied to NNNNNN.syslog of the same\n"
        f"# number (replaced each time, the newest {SYSLOG_KEEP} kept), to show what came before a hang or a restart; that ends when\n"
        "# a later run of this script has begun a newer log. Forked twice, as the DVFS manager's start below.\n"
        "( (trap '' HUP; umask 077\n"
        "\tPATH=/proc/boot:/system/bin:/usr/bin:$PATH; export PATH\n"
        f"\td={NETLOG}; mkdir -p $d || exit\n"
        "\tnewest() { ls $d | grep '^[0-9][0-9]*[.]log$' | sort | tail -1; }\n"
        "\tn=$(newest); n=${n%.log}\n"
        "\twhile [ \"${n#0}\" != \"$n\" ]; do n=${n#0}; done   # no leading zeros: not octal\n"
        "\tn=$(printf %06d $((${n:-0} + 1))); exec > $d/$n.log 2>&1; rm -f $d/.done.*; c=0\n"
        "\trun() {\n"
        "\t\tc=$((c + 1)); m=$d/.done.$c; echo \"## $*\"; (\"$@\"; echo \"rc $?\"; true > $m) &\n"
        "\t\tj=0; while [ ! -e $m ] && [ $j -lt 10 ]; do sleep 1; j=$((j + 1)); done\n"
        "\t\t[ -e $m ] && rm -f $m || echo \"## not ended after 10 s: $*\"\n"
        "\t}\n"
        "\techo \"netlog: boot $n: $(date)\"; run slog2info -b slm; sync\n"
        f"\tls $d | grep '^[0-9][0-9]*[.]log$' | sort -r | tail -n +{NETLOG_KEEP + 1} | while read f; do rm -f $d/$f; done\n"
        "\tfor w in 60 240; do\n"
        "\t\tsleep $w; echo; echo \"netlog: $w s later: $(date)\"\n"
        "\t\trun slog2info -b slm,pci_server,msix_rp1,io_sock,dhcpcd,devb_sdmmc_bcm2712,devb_nvme,io_usb_otg\n"
        "\t\trun gpio-rp1 get 32; run msix-rp1 6; run pidin ar; sync\n"
        "\t\trun ifconfig -v; run netstat -rn; run arp -an; run netstat -I cgem0\n"
        "\t\trun sysctl dev.miibus; run sysctl dev.cgem; sync\n"
        "\t\trun sh -c 'g=$(netstat -rn -f inet | awk \"/^default/ { print \\$2; exit }\"); echo \"gateway ${g:-none}\"\n"
        "\t\t\t[ -z \"$g\" ] || ping -c 3 $g'\n"
        "\t\trun netstat -I cgem0; sync\n"
        "\tdone; echo \"netlog: end: $(date)\"; sync\n"
        "\twhile [ \"$(newest)\" = $n.log ]; do\n"
        "\t\t{ echo \"syslog: boot $n: $(date)\"; slog2info; } > $d/.syslog.new 2>&1 && mv $d/.syslog.new $d/$n.syslog; sync\n"
        f"\t\tls $d | grep '^[0-9][0-9]*[.]syslog$' | sort -r | tail -n +{SYSLOG_KEEP + 1} | while read f; do rm -f $d/$f; done\n"
        "\t\tsleep 600 || exit\n"
        "\tdone) & ) < /dev/null > /dev/null 2>&1\n")


def dvfs_block():
    """boot.sh's start of the DVFS manager (boot on -dvfs)."""
    return (
        "# The DVFS manager (boot on -dvfs), when installed, once per boot: a hand run of this script finds\n"
        f"# {DVFS_BOOT} (/dev/shmem is emptied by a reboot; anything there but root's\n"
        "# regular file is removed first) and starts nothing. It says pending until the start has been tried, then\n"
        "# done (boot on -dvfs writes marked, for the boot it ran in); the target's tests wait for it.\n"
        "# In the background, so it never holds up the agent, and 120 s after this script starts (about 131 s after\n"
        "# boot), so not in the first 120 s after boot (private DESIGN_DVFS.md 4.1: the firmware's turbo from boot);\n"
        "# a wait that fails starts nothing. dvfsmgr.sh start refuses when one runs, and logs to its own log.\n"
        "# With dvfs/sd8 there (boot on -sd8), the first 90 s are also read, once, beside the wait: the ARM clock,\n"
        "# the core voltage and the temperature each second, read only (SD8), for 90 passes or until the wait is\n"
        f"# over ({SD8_STOP}), also when the wait fails. A reading that has not ended 30 s after that\n"
        "# (a firmware that does not answer) is killed, and nothing is started. Forked twice, so that no shell is\n"
        "# left as the agent's unwaited child.\n"
        f"{flag_clear()}\n"
        f"if [ -x {DVFS}/bin/dvfsmgr.sh ] && (set -C; echo pending > {DVFS_BOOT}) 2>/dev/null; then\n"
        "\t( (trap '' HUP\n"
        f"\trm -f {SD8_STOP}; r=\n"
        f"\tif [ -e {DVFS}/sd8 ]; then\n"
        f"\t\trm -f {DVFS}/sd8\n"
        "\t\t{ echo \"sd8: $(date)\"; i=0\n"
        f"\t\twhile [ $i -lt 90 ] && [ ! -e {SD8_STOP} ]; do\n"
        "\t\t\techo $i $(date +%s) $(for t in '0x00030002 8 8 3 0' '0x00030003 8 8 1 0' '0x00030006 8 8 0 0'; do\n"
        "\t\t\t\tLD_LIBRARY_PATH=/proc/boot /system/bin/vcmailbox $t; echo /; done)\n"
        "\t\t\tsleep 1; i=$((i + 1))\n"
        "\t\tdone\n"
        "\t\tif [ $i -lt 90 ]; then echo \"sd8 stopped by the end of the wait after $i passes: $(date)\"\n"
        f"\t\telse echo \"sd8 done: $i passes: $(date)\"; fi; }} >> {SD8_LOG} 2>&1 &\n"
        "\t\tr=$!\n"
        "\tfi\n"
        "\tsleep 120 && w=1 || w=\n"
        "\t# SD8, also after a wait that failed: stopped, given 30 s, then killed (kill -0 fails on QNX once\n"
        "\t# the child has ended, though not waited for: measured, dvfsmgr.sh)\n"
        "\tk=\n"
        "\tif [ -n \"$r\" ]; then\n"
        f"\t\ttrue > {SD8_STOP}\n"
        "\t\tj=0; while kill -0 $r 2>/dev/null && [ $j -lt 30 ]; do sleep 1; j=$((j + 1)); done\n"
        "\t\tif kill -0 $r 2>/dev/null; then\n"
        "\t\t\tkill $r; k=1\n"
        "\t\t\techo \"sd8 incomplete: $(date): a firmware read had not ended 30 s after the wait; the reading\" \\\n"
        f"\t\t\t\t\"was killed (a call that does not return may stay)\" >> {SD8_LOG}\n"
        "\t\tfi\n"
        "\tfi\n"
        "\tif [ -z \"$w\" ]; then\n"
        f"\t\techo \"boot: $(date): the 120 s wait failed: dvfsmgr.sh not started\" >> {DVFS_LOG}\n"
        "\telif [ -n \"$k\" ]; then\n"
        f"\t\techo \"boot: $(date): SD8's firmware read did not end: dvfsmgr.sh not started\" >> {DVFS_LOG}\n"
        "\telse\n"
        f"\t\techo \"boot: $(date): dvfsmgr.sh start\" >> {DVFS_LOG}\n"
        f"\t\t{DVFS_START_ENV} sh {DVFS}/bin/dvfsmgr.sh start -l {DVFS_LEVELS} >> {DVFS_LOG} 2>&1\n"
        "\tfi\n"
        f"\trm -f {SD8_STOP}\n"
        f"\t{flag_clear()}\n"
        f"\techo done > {DVFS_BOOT}) & ) < /dev/null > /dev/null 2>&1\n"
        "fi\n")


def boot_state():
    return remote(f"""
        echo "hook lines in {POST}: $(grep -c '^{HOOK_MARK}' {POST})"
        test -e {BOOT} || echo 'no boot script'
        grep -v '^[[:space:]]*#' {BOOT} 2>/dev/null | grep -e 'exec ' -e 'launch_panel -daemon' -e 'dvfsmgr.sh start '
        test -x {DVFS}/bin/dvfsmgr.sh && echo 'DVFS manager installed' || echo 'DVFS manager not installed'
        test -e {DVFS}/sd8 && echo 'SD8 is read at the next boot'
        rs test -e {DVFS_BOOT} && echo "this boot's start of the DVFS manager: $(rs cat {DVFS_BOOT})"
        rs grep '^boot: ' {DVFS_LOG} 2>/dev/null | tail -1
        echo "launcher panels running: $(rs pidin -f n | grep -c launch_panel)"   # root's, so pidin as root
        rs tail -3 {DEST}/var/launch.log 2>/dev/null
    """, check=False)


# Puts the candidate $C (in STAGE) in place of POST, only when it is whole: it still has the image's last two steps,
# it has the lines it should ($N), and it parses. Then .new and a rename, so POST is the old file or the new, never half.
PUT_POST = f"""
    grep -q '^echo Process count' $C && grep -q '^exit 0' $C || {{ echo "{POST}: candidate incomplete, not installed"; exit 1; }}
    test $(( $(wc -l < $C) )) -eq "$N" || {{ echo "{POST}: candidate has $(( $(wc -l < $C) )) lines, not $N: not installed"; exit 1; }}
    sh -n $C
    rs cp $C {POST}.new
    rs chown root:root {POST}.new; rs chmod 555 {POST}.new
    rs mv {POST}.new {POST}
    sync
"""
WITHOUT_HOOK = f"grep -v '{HOOK_MARK}' {POST} | grep -v '^\\[ -x {BOOT} \\]'"


def boot(args):
    if not args:
        print(boot_state())
        return
    if args[0] == "on":
        dvfs, sd8 = "-dvfs" in args[1:], "-sd8" in args[1:]
        if sd8 and not dvfs:
            sys.exit("-sd8 needs -dvfs")
        opts = serve_options([a for a in args[1:] if a not in ("-dvfs", "-sd8")])
        block = dvfs_block() if dvfs else ""
        log, panel_log = f"{DEST}/var/serve.log", f"{DEST}/var/launch.log"
        with tempfile.TemporaryDirectory() as tmp:   # boot.sh is written here and copied to the target
            script = Path(tmp) / "boot.sh"
            script.write_text(
                "#!/bin/sh\n"
                f"# Starts the OpticNerve agent at boot (as root), and the launcher panel when it is installed, from the\n"
                f"# line `opticnerve_deploy.py boot on` added to\n"
                f"# {POST}. Written by that step; `boot off` deletes it.\n"
                + netlog_block() +
                "# A target whose image's own Screen does not suit keeps a script that restarts it in etc/screen.sh\n"
                "# (the QEMU guest without a GPU: host/qemu/guest_boot.sh); it runs first.\n"
                f"if [ -x {SCREEN_SH} ]; then echo \"boot: $(date): screen.sh\" >> {log}; {SCREEN_SH} >> {log} 2>&1; fi\n"
                + block +
                f"waitfor /dev/screen/ 30 || {{ echo \"boot: $(date): no /dev/screen, agent not started\" >> {log}; exit 1; }}\n"
                "# The launcher panel, unless one runs (boot.sh run by hand): in the background, so it never holds up the\n"
                "# agent, once the image's own launcher is up (up to 30 s), so the panel opens over it. Started as\n"
                "# host/tools/launch_panel.sh start does; -daemon returns at once, and how it went is in launch.log.\n"
                f"if [ -x {DEST}/bin/launch_panel ] && ! pidin -f n | grep -q launch_panel; then\n"
                "\t(i=0; while [ $i -lt 30 ] && ! pidin -f n | grep -q demolauncher; do sleep 1; i=$((i + 1)); done\n"
                f"\techo \"boot: $(date): launch_panel\" >> {panel_log}\n"
                f"\tcd / && LD_LIBRARY_PATH=/proc/boot:/system/lib:/system/lib/dll {DEST}/bin/launch_panel -daemon "
                f"< /dev/null >> {panel_log} 2>&1) &\n"
                "fi\n"
                "test -e /dev/opticnerve && exit 0   # an agent runs already\n"
                f"echo \"boot: $(date): serve{opts}\" >> {log}\n"
                f"cd / && exec {DEST}/bin/opticnerve serve -passfile={DEST}/etc/vncpasswd{opts} < /dev/null > /dev/null "
                f"2>> {log}\n",
                newline="\n")
            remote(f"mkdir -p {STAGE} && chmod 700 {STAGE}")
            copy(script, f"{STAGE}/boot.sh")
        out = remote(f"""
            set -e
            test -x {DEST}/bin/opticnerve || {{ echo 'not installed'; rm -rf {STAGE}; exit 1; }}
            {f"test -x {DVFS}/bin/dvfsmgr.sh || {{ echo 'the DVFS manager is not installed ({DVFS}/bin/): -dvfs "
             f"refused, nothing changed'; rm -rf {STAGE}; exit 1; }}" if dvfs else ""}
            sh -n {STAGE}/boot.sh
            rs cp {STAGE}/boot.sh {BOOT}.new
            rs chown root:root {BOOT}.new; rs chmod 755 {BOOT}.new
            rs mv {BOOT}.new {BOOT}
            {f"rs touch {DVFS}/sd8" if sd8 else f"rs rm -f {DVFS}/sd8 {SD8_STOP}"}
            # this boot needs no start from a hand run of boot.sh: the flag says marked (when there is none yet)
            {f"rs sh -c '{flag_clear()}; test -e {DVFS_BOOT} || (set -C; echo marked > {DVFS_BOOT})' "
             "2>/dev/null || true" if dvfs else ""}
            # the backup is the file without our lines: taken afresh whenever it has none (a later edit by anyone kept)
            test "$(grep -c '^{HOOK_MARK}' {POST})" -ne 0 || rs cp -p {POST} {POST_BACKUP}
            # the hook goes before the image's last step (its process count), once
            {WITHOUT_HOOK} > {STAGE}/without
            awk -v hook='{HOOK}' '/^echo Process count/ && !done {{ printf "%s", hook; done = 1 }} {{ print }}
                END {{ if (!done) exit 1 }}' {STAGE}/without > {STAGE}/post || {{ echo 'no "echo Process count" in {POST}: no hook added'; exit 1; }}
            C={STAGE}/post; N=$(( $(wc -l < {STAGE}/without) + 2 ))
            {PUT_POST}
            rm -rf {STAGE}
            diff {POST_BACKUP} {POST} || true
        """)
        print(out)
        print(f"boot on: {POST} starts {BOOT} (serve -passfile={DEST}/etc/vncpasswd{opts}, and the launcher panel "
              f"when installed{', and the DVFS manager after 120 s' if dvfs else ''}"
              f"{', SD8 read at the next boot' if sd8 else ''}); backup {POST_BACKUP}")
    elif args == ["off"]:
        out = remote(f"""
            set -e
            rs rm -f {BOOT} {DVFS}/sd8 {SD8_STOP}
            if [ "$(grep -c '^{HOOK_MARK}' {POST})" -eq 0 ]; then echo '{POST}: no hook, not changed'; exit 0; fi
            mkdir -p {STAGE} && chmod 700 {STAGE}
            {WITHOUT_HOOK} > {STAGE}/post
            C={STAGE}/post; N=$(( $(wc -l < {POST}) - 2 ))
            {PUT_POST}
            rm -rf {STAGE}
            if rs test -f {POST_BACKUP}; then
                if diff {POST_BACKUP} {POST} > /dev/null; then rs rm {POST_BACKUP}; echo '{POST}: as before boot on'
                else echo '{POST}: differs from {POST_BACKUP} (changed since boot on): backup kept'; fi
            fi
        """)
        print(out)
        print(f"boot off: {POST} no longer starts the agent (nor the DVFS manager); a running agent, and a running "
              "or pending DVFS manager, keep running (dvfsmgr.sh stop ends the manager)")
    else:
        sys.exit("usage: opticnerve_deploy.py boot [on [-dvfs [-sd8]] [OPTION...] | off]")


def status():
    print(remote(f"{DEST}/bin/opticnerve status", check=False))


def switch(name, args):
    if args not in ([], ["on"], ["off"]):
        sys.exit(f"usage: opticnerve_deploy.py {name} [on|off]")
    print(remote(f"rs {DEST}/bin/opticnerve {name} {' '.join(args)}"))


def stop():
    out = remote(f"""
        if test -e /dev/opticnerve; then rs {DEST}/bin/opticnerve stop && echo stopped; else echo 'not running'; fi
        rs tail -3 {DEST}/var/serve.log 2>/dev/null
    """, check=False)
    print(out)


def undo():
    stop()
    if remote(f"grep -c '^{HOOK_MARK}' {POST}", check=False).strip() not in ("", "0"):
        boot(["off"])   # the image's startup script as it was
    if (TOOLS / "launch_panel.sh").is_file():   # the launcher panel and the apps it started
        try:
            r = subprocess.run(["bash", str(TOOLS / "launch_panel.sh"), "stop", "-apps"], capture_output=True,
                               text=True, timeout=120)
            print((r.stdout + r.stderr).strip())
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"launcher panel not stopped: {e}")
    out = remote(f"""
        rs slay -f opticnerve 2>/dev/null
        rs slay -f launch_panel 2>/dev/null
        rs rm -rf {STAGE}
        rs sh -c 'for f in {DEST}/* {DEST}/.[!.]*; do case $f in {DEST}/dvfs) ;; *) rm -rf "$f" ;; esac; done'
        rs rmdir {DEST} 2>/dev/null
        ls -d {DEST} 2>&1; ls {DEST} 2>/dev/null
        test -e /dev/opticnerve && echo 'device still there' || echo 'device gone'
        echo "core dumps: $(rs ls /data/var/dumper | wc -l)"
        rs pidin -p vncserv -f an | tail -1
    """, check=False)
    print(out)
    print(f"removed {DEST} but its dvfs/ (the DVFS manager's own install, if there; a running manager is not "
          "stopped: dvfsmgr.sh stop); vncserv line above should show the image's own vncserv, unchanged")


DVFS_FILES = ("dvfsmgr-rpi5", "dvfs_hold", "power_panel", "dvfs_core_test")   # built by make in dvfs/


def dvfs_missing(folder):
    """The DVFS manager's files not built in folder; checked before anything reaches the target."""
    return [n for n in DVFS_FILES if not (Path(folder) / n).is_file()]


def remote_sha256(paths):
    """The SHA-256 of each file on the target, by its path ('' where it could not be read)."""
    out = remote(" ; ".join(f"sha256sum {f} 2>/dev/null || openssl dgst -sha256 -r {f}" for f in paths), check=False)
    got = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            got[parts[-1].lstrip("*")] = parts[0]
    return {f: got.get(f, "") for f in paths}


def dvfs_install(folder):
    """The DVFS manager's files into DVFS/bin, each as root, 755, copied in as .new and renamed (a running panel or
    manager goes on with the file it started with), as docs/CONFIG_MANAGEMENT.md records."""
    folder = Path(folder)
    missing = dvfs_missing(folder)
    if missing:
        sys.exit(f"not built: {', '.join(missing)} in {folder}: build them with make in dvfs/ (the SDP's "
                 "environment set)")
    files = [folder / n for n in DVFS_FILES] + [ROOT / "dvfs" / "qnx" / "dvfsmgr.sh"]
    if b"\r" in files[-1].read_bytes():
        sys.exit(f"{files[-1]} has CR line ends, which the target's sh does not take: check it out again with LF "
                 "(.gitattributes keeps *.sh LF)")
    if remote("test -e /dev/dvfs_ext && echo up", check=False).strip() == "up":
        # the guardian's restore runs dvfsmgr-rpi5 -r by its path, and stop is the script: both act on the running
        # manager's records, so neither changes under a manager that runs (panels and dvfs_hold may)
        have = remote_sha256([f"{DVFS}/bin/{n}" for n in ("dvfsmgr-rpi5", "dvfsmgr.sh")])
        changed = [f.name for f in files if f.name in ("dvfsmgr-rpi5", "dvfsmgr.sh")
                   and have[f"{DVFS}/bin/{f.name}"] != sha256(f)]
        if changed:
            sys.exit(f"the manager runs and {', '.join(changed)} would change: stop it first "
                     f"(sudo sh {DVFS}/bin/dvfsmgr.sh stop on the target), install, then start it again")
    remote(f"mkdir -p {STAGE} && chmod 700 {STAGE}")
    for f in files:
        copy(f, f"{STAGE}/{f.name}")
    put = "\n".join(f"""        rs cp {STAGE}/{f.name} {DVFS}/bin/{f.name}.new
        rs chown root:root {DVFS}/bin/{f.name}.new
        rs chmod 755 {DVFS}/bin/{f.name}.new
        rs mv -f {DVFS}/bin/{f.name}.new {DVFS}/bin/{f.name}""" for f in files)
    remote(f"""
        set -e
        rs mkdir -p {DVFS}/bin
        rs chown root:root {DVFS} {DVFS}/bin
        rs chmod 755 {DVFS} {DVFS}/bin
{put}
        rm -rf {STAGE}
    """)
    got = remote_sha256([f"{DVFS}/bin/{f.name}" for f in files])
    for f in files:
        want, have = sha256(f), got[f"{DVFS}/bin/{f.name}"]
        if have != want:
            sys.exit(f"installed {f.name} differs: want {want}, target has {have!r}")
        print(f"installed {DVFS}/bin/{f.name} (root, 755), SHA-256 {want}")
    if remote("test -e /dev/dvfs_ext && echo up", check=False).strip() == "up":
        print("the manager runs (its own files unchanged); a panel that is open goes on with the program it started "
              "with until it is opened again")
    # /dev/dvfs is the mbox group's (as the firmware's mailbox is); read from /etc/group: id over SSH may not list it
    mbox = remote("grep '^mbox:' /etc/group", check=False).strip()
    if USER not in mbox.rsplit(":", 1)[-1].split(","):
        print(f"note: {USER} is not in the mbox group ({mbox or 'no mbox group'}): its power panel shows the "
              "manager's values but cannot set a level")
    print(f"start it: sudo sh {DVFS}/bin/dvfsmgr.sh start on the target, or at every boot: boot on -dvfs (with "
          "serve's options); the launcher panel shows its Power Panel tile from its next start")
    print("undo: python host/tools/opticnerve_deploy.py dvfs undo")


def dvfs_undo():
    """Stops the manager (dvfsmgr.sh stop puts the clock back to 1500 MHz), ends the power panels and the host
    panels' dvfs_hold -serve, and deletes DVFS and the manager's logs. Refused while boot.sh starts the manager or
    this boot's start is pending; nothing is deleted unless the stop succeeded and no manager serves /dev/dvfs, so
    the guardian and the files that put the clock back are never taken away while they may still be needed."""
    if remote(f"rs grep -c 'dvfsmgr.sh start' {BOOT} 2>/dev/null", check=False).strip() not in ("", "0"):
        sys.exit(f"{BOOT} starts the DVFS manager at boot: take that out first with boot on (serve's options) "
                 "without -dvfs, or boot off")
    if remote(f"cat {DVFS_BOOT} 2>/dev/null", check=False).strip() == "pending":
        sys.exit("this boot's start of the DVFS manager is still pending (about 2 minutes after boot): try again "
                 "once it is done")
    # stop's worst case is about 2.5 minutes (its TERM wait, the guardian's 60 s, a restore's 60 s): 300 s
    out = remote(f"""
        if [ -x {DVFS}/bin/dvfsmgr.sh ]; then
            rs sh {DVFS}/bin/dvfsmgr.sh stop || {{ echo 'dvfsmgr.sh stop failed: nothing deleted'; exit 1; }}
        elif [ -e /dev/dvfs ]; then
            echo 'no dvfsmgr.sh, but a manager serves /dev/dvfs: nothing deleted'; exit 1
        fi
        if [ -e /dev/dvfs ] || [ -e /dev/dvfs_ext ]; then echo 'a manager still serves /dev/dvfs: nothing deleted'; exit 1; fi
        rs slay -f power_panel 2>/dev/null
        rs slay -f dvfs_hold 2>/dev/null
        rs rm -rf {DVFS} {DVFS_LOG} {SD8_LOG}
        rs rmdir {DEST} 2>/dev/null   # the agent's undo leaves it when dvfs/ was all that kept it
        if [ -e {DVFS} ]; then echo '{DVFS} is still there'; exit 1; fi
        echo '{DVFS} gone'
    """, check=False, timeout=300)
    print(out)
    if not out.endswith(f"{DVFS} gone"):
        sys.exit("dvfs undo did not finish: see above")
    print(f"removed {DVFS}, {DVFS_LOG} and {SD8_LOG}; the launcher panel leaves out its Power Panel tile from its "
          "next start")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("install", "start", "boot", "status", "pointer", "mouse", "stop", "undo",
                                                "dvfs"):
        sys.exit(__doc__)
    if sys.argv[1] == "dvfs" and not (len(sys.argv) == 2 or sys.argv[2:] == ["undo"] or
                                      (sys.argv[2] == "install" and len(sys.argv) <= 4)):
        sys.exit(__doc__)
    dvfs_folder = Path(sys.argv[3] if len(sys.argv) > 3 else ROOT / "dvfs" / "build" / "aarch64le")
    if sys.argv[1:3] == ["dvfs", "install"] and dvfs_missing(dvfs_folder):   # before the password: no target needed
        sys.exit(f"not built: {', '.join(dvfs_missing(dvfs_folder))} in {dvfs_folder}: build them with make in dvfs/ "
                 "(the SDP's environment set)")
    if not os.environ.get("ON_LOGIN_PASSWORD"):
        sys.exit("set ON_LOGIN_PASSWORD")
    cmd = sys.argv[1]
    if cmd == "install":
        install(sys.argv[2] if len(sys.argv) > 2 else ROOT / "agent" / "build" / "aarch64le" / "opticnerve")
    elif cmd == "start":
        start(sys.argv[2:])
    elif cmd == "boot":
        boot(sys.argv[2:])
    elif cmd in ("pointer", "mouse"):
        switch(cmd, sys.argv[2:])
    elif cmd == "dvfs":
        if sys.argv[2:3] == ["install"]:
            dvfs_install(dvfs_folder)
        elif sys.argv[2:3] == ["undo"]:
            dvfs_undo()
        else:
            print(remote(f"if [ -x {DVFS}/bin/dvfsmgr.sh ]; then rs sh {DVFS}/bin/dvfsmgr.sh status; "
                         "else echo 'the DVFS manager is not installed'; fi", check=False))
    else:
        {"status": status, "stop": stop, "undo": undo}[cmd]()


if __name__ == "__main__":
    main()
