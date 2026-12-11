"""The Pi 5 DVFS tests (marker `pi`, run with --pi): dvfsmgr-rpi5, dvfs_hold and the power panel, built here with the
SDP and run from a folder of their own on the target.

    python -m pytest --pi -m pi test_dvfs.py
    python -m pytest --pi --watched -m watched test_dvfs.py      the panel click test (moves the pointer)

The clock is the firmware's, so each test that changes it leaves it at 1500 MHz, and the module's teardown checks
that. The installed manager (/data/opticnerve/dvfs/, which `opticnerve_deploy.py boot on -dvfs` starts at boot) is
stopped for the module and started again after it, with the options it had; its start at boot, when pending, is
waited for first. Load runs at the top level for at most LOAD_S seconds, in loops that end themselves: the design
allows nothing longer at 2.4 GHz until the ten-minute heat test (SD6) has run. The panel is started detached
((cmd &) with every stream redirected): pi_ssh.sh's session otherwise lasts as long as the panel. They skip, rather
than disturb, while a power panel, a DVFS client (dvfs_hold), or a manager other than the installed one, or not
plainly running under its guardian, is running.
"""
import os
import re
import subprocess
import shutil
import sys
import time
import uuid
from pathlib import Path

import pytest

from conftest import ROOT, SH, TOOLS, dvfs_boot_pending, pi_ssh, run

pytestmark = [pytest.mark.pi, pytest.mark.slow]

LEVELS = [2400, 2000, 1800, 1500]
LOAD_S = 8
LOG = "/data/var/log/dvfsmgr.log"
INSTALLED = "/data/opticnerve/dvfs/bin"   # pidin shows it without the leading /
MODULE_MARK = f"=== test_dvfs module {uuid.uuid4().hex[:8]}"   # the log from here on is this module's


@pytest.fixture(scope="session")
def dvfs_build(tmp_path_factory):
    """dvfs/ built for aarch64le in a scratch copy (with agent/demo, whose font the panel uses)."""
    sdp = Path(os.environ.get("QNX_SDP_DIR") or Path.home() / "qnx805")
    if not (sdp / "qnxsdp-env.sh").is_file() or not SH:
        pytest.skip(f"no QNX SDP at {sdp} (set QNX_SDP_DIR)")
    work = tmp_path_factory.mktemp("dvfs")
    shutil.copytree(ROOT / "dvfs", work / "dvfs", ignore=shutil.ignore_patterns("build"))
    shutil.copytree(ROOT / "agent" / "demo", work / "agent" / "demo")
    env = dict(os.environ, QNX_SDP_DIR=str(sdp), WORK=str(work / "dvfs"))
    env["FAKE_FW"] = fake_dir() + "/vcmailbox"
    env["MSYS2_ARG_CONV_EXCL"] = "FAKE_FW="   # else Git Bash makes the target's /data/... a Windows path
    shell = SH if os.name == "nt" else (shutil.which("bash") or SH)
    r = subprocess.run([shell, "-c", '. "$QNX_SDP_DIR/qnxsdp-env.sh" > /dev/null && make -C "$WORK" && '
                                     'make -C "$WORK" fake FAKE_FW="$FAKE_FW"'],
                       env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    return work / "dvfs"


def fake_dir():
    """Where the fake firmware's manager runs on the target: a fixed path, built into it (make fake)."""
    return f"/data/home/{os.environ['ON_LOGIN_USER']}/dvfsfake"


def copy_to(files, folder):
    import on_env
    dest = f"{os.environ['ON_LOGIN_USER']}@{on_env.ssh_host()}:{folder}/"
    r = subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-P", os.environ["ON_SSH_PORT"], *files, dest],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:   # no key on the target: the password, as pi_ssh.sh falls back to it
        r = subprocess.run(["scp", "-q", "-o", "PubkeyAuthentication=no", "-P", os.environ["ON_SSH_PORT"], *files, dest],
                           env=dict(os.environ, SSH_ASKPASS=str(TOOLS / "pi_askpass.sh"),
                                    SSH_ASKPASS_REQUIRE="force", DISPLAY="x"),
                           capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def log_since(mark):
    """The manager's log from the line `mark` on."""
    return ssh(f"rs sed -n '/{mark}/,$p' {LOG}")[1]


def mark_log(mark):
    ssh(f"rs sh -c 'echo \"{mark}\" >> {LOG}'")


def start_again(work, opts=""):
    """Starts the manager as the module has it, once the guardian before it has gone (start refuses until then)."""
    rc, out = ssh(f"i=0; while [ $i -lt 20 ]; do rs sh {work}/dvfsmgr.sh start -l {','.join(map(str, LEVELS))} "
                  f"{opts} && break; i=$((i + 1)); sleep 2; done")
    assert "started" in out, out


def kill_guard():
    """Ends, with KILL, the process the guardian's file names, only when it runs dvfsmgr.sh (a test's failure
    handler, for a guardian dvfsmgr.sh may not know; R-006 BA-04)."""
    ssh("g=$(rs cat /dev/shmem/dvfsmgr-guard.pid 2>/dev/null) && [ -n \"$g\" ] && "
        "rs pidin -p $g -f A | grep -q 'dvfsmgr\\.sh ' && rs kill -9 $g")


def ssh(cmd, timeout=120):
    rc, out = pi_ssh(cmd, timeout=timeout)
    return rc, out


def ext(work):
    """/dev/dvfs_ext as a dict."""
    rc, out = ssh(f"{work}/dvfs_hold -read ext")
    assert rc == 0, out
    return dict(line.split(" ", 1) for line in out.splitlines() if " " in line)


def firmware_hz():
    rc, out = ssh("vcmailbox 0x00030002 8 8 3 0")
    words = out.split()
    assert rc == 0 and len(words) >= 7 and words[5] == "0x00000003", out
    return int(words[6], 16)


def wait_for(pred, secs, step=0.5):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


def procs(*names):
    """How many of the target's processes, root's too, have one of the names in their program or arguments; pidin
    must answer (a failed one is not taken for none: V-09)."""
    rc, out = ssh("rs pidin -f anA")
    assert rc == 0 and "procnto" in out, f"pidin did not answer: {out}"
    return sum(1 for line in out.splitlines() if any(n in line for n in names))


def gone(pid):
    """The process has ended (as root, which sees every process)."""
    return "gone" in ssh(f"rs sh -c 'test -e /proc/{pid}/exefile && echo alive || echo gone'")[1]


@pytest.fixture(scope="module")
def dvfs(target, dvfs_build):
    """The four programs in a folder of their own on the target, the manager running with four levels; afterwards the
    manager stopped, the clock checked at 1500 MHz and the folder removed. The installed manager, if it runs, is
    stopped first and started again at the end with the options it had."""
    pending = dvfs_boot_pending()
    if pending:
        pytest.skip(pending)
    if procs("power_panel", "sbengine"):   # ours, or the sbpanel tile's engine
        pytest.skip("a power panel is already running on the target")
    if procs("dvfs_hold"):
        pytest.skip("a DVFS client (dvfs_hold) is running on the target")
    restart = None   # the installed manager's options, when it was stopped here
    if procs("dvfsmgr-rpi5", "dvfsmgr.sh"):
        # the installed one only, whole (the manager under its guardian, its heartbeat moving); any other is
        # someone's own and left alone
        rc, st = ssh(f"rs sh {INSTALLED}/dvfsmgr.sh status")
        # its options, from the guardian's arguments (dvfsmgr.sh guard OPTIONS), for the start again
        rc, guard = ssh("rs pidin -p $(rs cat /dev/shmem/dvfsmgr-guard.pid) -f A")
        mark = f"{INSTALLED}/dvfsmgr.sh guard"
        args = guard.split(mark, 1)[1].splitlines()[0].strip() if mark in guard else None
        whole = "dvfsmgr.sh: running" in st and "dvfsmgr.sh: guardian" in st and re.search(r"^sample ", st, re.M)
        if procs("dvfsmgr-rpi5", "dvfsmgr.sh") != procs(INSTALLED[1:] + "/dvfsmgr") or not whole or args is None \
                or not re.fullmatch(r"[-\w.,= ]*", args):
            pytest.skip(f"a DVFS manager other than the installed one, or not plainly running, is on the target: {st}"
                        f" (its guardian: {guard.strip()})")
        rc, out = ssh(f"rs sh {INSTALLED}/dvfsmgr.sh stop")
        assert rc == 0 and "stopped;" in out, \
            f"the installed manager did not stop at 1500 MHz, and may be left stopped: {out}"
        restart = args
    try:
        yield from module_folder(dvfs_build)
    finally:
        if restart is not None:
            rc, out = ssh(f"rs sh {INSTALLED}/dvfsmgr.sh start {restart}")
            assert rc == 0 and "started" in out, \
                f"the installed manager did not start again ({restart or 'no options'}), left stopped: {out}"


def module_folder(dvfs_build):
    """dvfs's folder on the target and its manager (a generator, the fixture's body)."""
    work = f"/data/home/{os.environ['ON_LOGIN_USER']}/dvfstest-{uuid.uuid4().hex[:12]}"
    rc, out = ssh(f"mkdir {work}")
    assert rc == 0, out
    files = [str(dvfs_build / "build" / "aarch64le" / n) for n in ("dvfsmgr-rpi5", "dvfs_hold", "dvfs_core_test",
                                                                    "power_panel")]
    files.append(str(dvfs_build / "qnx" / "dvfsmgr.sh"))
    copy_to(files, work)
    mark_log(MODULE_MARK)
    rc, out = ssh(f"chmod 755 {work}/* && rs sh {work}/dvfsmgr.sh start -l {','.join(map(str, LEVELS))}")
    assert rc == 0 and "started" in out, out
    try:
        assert wait_for(lambda: ext(work).get("sample", "0") != "0", 5), "no sample from the manager"
        yield work
    finally:
        rc, stop = ssh(f"slay -f power_panel >/dev/null 2>&1; rs sh {work}/dvfsmgr.sh stop")
        hz = firmware_hz()
        ssh(f"rm -r {work}")
        assert hz == 1500000000, f"the clock was left at {hz} Hz"
        assert rc == 0 and "stopped;" in stop, f"dvfsmgr.sh stop did not confirm 1500 MHz: {stop}"


def test_dvfs_core_test(dvfs):
    """DH01-DH11: the policy core's own checks, on the target."""
    rc, out = ssh(f"{dvfs}/dvfs_core_test")
    assert rc == 0 and out.strip().startswith("PASS"), out[-1500:]


def test_priorities(dvfs):
    """DP: the manager runs FIFO at 64, the first privileged priority, in one thread, and its guardian at 65, above
    it (E-02)."""
    rc, mgr = ssh("rs pidin -p $(cat /dev/shmem/dvfsmgr-rpi5.pid) -f p")
    rc2, guard = ssh("rs pidin -p $(cat /dev/shmem/dvfsmgr-guard.pid) -f p")
    assert rc == 0 and mgr.split()[1:] == ["64f"], mgr
    assert rc2 == 0 and guard.split()[1:] == ["65f"], guard


def test_guardian_known_when_started_as_at_boot(dvfs):
    """DB: started as boot.sh starts it (opticnerve_deploy.py boot on -dvfs: from boot's environment, PATH
    /proc/boot first, through DVFS_START_ENV), the manager runs under its guardian and dvfsmgr.sh knows that guardian
    (status names it); under boot's own sh (ksh) it did not (2026-12-07)."""
    sys.path.insert(0, str(TOOLS))
    import opticnerve_deploy
    # boot.sh's own start line, pointed at this module's folder and levels, without its redirection to the log
    line = next(l.strip() for l in opticnerve_deploy.dvfs_block().splitlines() if "dvfsmgr.sh start -l" in l)
    levels = ",".join(map(str, LEVELS))
    start = line.split(" >>")[0].replace(f"{opticnerve_deploy.DVFS}/bin/dvfsmgr.sh start -l {opticnerve_deploy.DVFS_LEVELS}",
                                         f"{dvfs}/dvfsmgr.sh start -l {levels}")
    assert start != line.split(" >>")[0], line
    rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop")
    assert rc == 0 and "stopped;" in out, out
    try:
        # boot's environment, as post_startup.sh gives it: PATH /proc/boot first (env -i: nothing else of ours)
        rc, out = ssh(f"i=0; while [ $i -lt 20 ]; do rs env -i PATH=/proc/boot:/system/bin sh -c 'cd /; {start} "
                      "< /dev/null' && break; i=$((i + 1)); sleep 2; done")
        assert rc == 0 and "dvfsmgr.sh: started" in out, out
        rc, st = ssh(f"rs sh {dvfs}/dvfsmgr.sh status")
        rc2, guard = ssh("rs pidin -p $(rs cat /dev/shmem/dvfsmgr-guard.pid) -f A")
        assert rc == 0 and "dvfsmgr.sh: guardian" in st and f"{dvfs}/dvfsmgr.sh guard -l {levels}" in guard, \
            st + guard
    except BaseException:
        # a guardian dvfsmgr.sh cannot name would make the next stop restore beside it: end it first, then stop
        # the manager (which restores), and start the module's manager again
        kill_guard()
        ssh(f"rs sh {dvfs}/dvfsmgr.sh stop")
        start_again(dvfs)
        raise


def test_start_status_stop_under_ksh(dvfs):
    """DK: under the image's own sh (ksh, /proc/boot first in PATH, without DVFS_START_ENV) dvfsmgr.sh starts the
    manager under a guardian it knows (status names it, and its arguments still read "dvfsmgr.sh guard OPTIONS": a
    top-level shift in the guardian rewrote them, measured 2026-12-07) and stops it at 1500 MHz."""
    levels = ",".join(map(str, LEVELS))
    ksh = f"rs env -i PATH=/proc/boot:/system/bin sh -c 'cd /; sh {dvfs}/dvfsmgr.sh"
    rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop")
    assert rc == 0 and "stopped;" in out, out
    try:
        rc, out = ssh(f"i=0; while [ $i -lt 20 ]; do {ksh} start -l {levels} < /dev/null' && break; i=$((i + 1)); "
                      "sleep 2; done")
        assert rc == 0 and "dvfsmgr.sh: started" in out, out
        rc, st = ssh(f"{ksh} status'")
        rc2, guard = ssh("g=$(rs cat /dev/shmem/dvfsmgr-guard.pid); rs pidin -p $g -f A; rs cat /proc/$g/exefile")
        assert rc == 0 and "dvfsmgr.sh: guardian" in st and f"{dvfs}/dvfsmgr.sh guard -l {levels}" in guard, \
            st + guard
        # R-006 BA-03: the guardian's program is the image's sh (/proc/boot/sh, a link to ksh; exefile ends in a NUL)
        assert guard.replace("\0", "").strip().splitlines()[-1] == "/proc/boot/sh", f"not under ksh: {guard}"
        mark = f"=== test_start_status_stop_under_ksh {uuid.uuid4().hex[:8]}"
        mark_log(mark)
        rc, out = ssh(f"{ksh} stop'")
        assert rc == 0 and "stopped;" in out and "still running after 10 s" not in out, out
        # TERM ended the manager, then the guardian's restore, and only after it stop's own (as test_stop_by_term)
        steps = re.findall(r"dvfsmgr: ended, rate 1500 MHz$|manager ended with 0|restore confirmed 1500 MHz|"
                           r"restored 1500 MHz", log_since(mark), re.M)
        assert steps == ["dvfsmgr: ended, rate 1500 MHz", "manager ended with 0", "restore confirmed 1500 MHz",
                         "restored 1500 MHz", "restore confirmed 1500 MHz", "restored 1500 MHz"], steps
        assert firmware_hz() == 1500000000
    except BaseException:
        kill_guard()
        ssh(f"rs sh {dvfs}/dvfsmgr.sh stop")
        raise
    finally:
        start_again(dvfs)


def test_put_clears_what_is_in_the_way(dvfs):
    """DL (R-005 AI-02): put(), which records the guardian's and the manager's process IDs, takes the path whatever
    is there (a symbolic link, also one that leads nowhere, a folder, a FIFO, a file naming no guardian), and keeps
    the file of a live guardian. /dev/shmem itself allows no links, folders or FIFOs (measured 2026-12-07), so it runs
    on dvfsmgr.sh's own functions in a folder of the test's; the owner there is the login user, as root is in
    /dev/shmem."""
    f = f"{dvfs}/put"
    rc, out = ssh(
        f"mkdir {f} && sed -n '1,/^case \"$1\" in/p' {dvfs}/dvfsmgr.sh | sed '$d' > {f}/fn.sh && cd {f} && "
        "echo x > t; sh -c 'sleep 20; :' dvfsmgr.sh guard & g=$!; "
        "for s in /proc/boot/sh /usr/bin/sh; do for p in l1 l2 d p o; do rm -rf w; case $p in "
        "l1) ln -s t w ;; l2) ln -s nowhere w ;; d) mkdir w && echo y > w/y ;; p) mkfifo w ;; o) echo 999999 > w ;; "
        "esac; $s -c '. ./fn.sh; put 4242 w' && [ -f w ] && [ ! -h w ] && read -r v < w && echo \"$s $p $v\"; done; "
        "echo $g > w; $s -c '. ./fn.sh; put 4242 w' || echo \"$s live kept $(cat w)\"; done; "
        "cat t; kill $g")
    assert rc == 0, out
    for s in ("/proc/boot/sh", "/usr/bin/sh"):
        for p in ("l1", "l2", "d", "p", "o"):
            assert f"{s} {p} 4242" in out, out
        assert re.search(rf"^{s} live kept \d+$", out, re.M), out
    assert out.splitlines()[-1].strip() == "x", out   # the link's target was not written through


def test_refused_while_a_manager_runs(dvfs):
    """DM: with the manager running, the restore (-r, and dvfsmgr.sh restore) and a second start are refused, and
    the clock and the manager are left as they were (G-07, G-09)."""
    rc, out = ssh(f"rs {dvfs}/dvfsmgr-rpi5 -r; echo rc=$?; rs sh {dvfs}/dvfsmgr.sh restore; echo rc=$?; "
                  f"rs sh {dvfs}/dvfsmgr.sh start; echo rc=$?")
    assert "a manager runs: no restore" in out and "rc=4" in out, out
    assert "use stop" in out and "already running" in out and out.count("rc=1") == 2, out
    assert ext(dvfs).get("manager_pid") == ssh("cat /dev/shmem/dvfsmgr-rpi5.pid")[1].strip(), "the manager changed"


def test_samples_resume_after_load_at_63(dvfs):
    """DP: load at priority 63 FIFO (the highest an unprivileged thread can have) on every CPU, for about 8 s: the
    firmware calls may wait for it to end (accepted, R-003 V-01, README), but the manager is not killed by the watchdog
    and its samples go on once a second after it. The load ends itself (a counted loop; ssh is starved meanwhile), and
    each loop writes its start and end: all four ran for 2 s or more, at the same time, within the test's time (M-06,
    K-08, S-12, V-10, Y-06)."""
    mark = f"=== test_load_at_63 {uuid.uuid4().hex[:8]}"
    mark_log(mark)
    pid = ext(dvfs)["manager_pid"]
    done = f"{dvfs}/load.times"
    ssh(f"rm -f {done}")
    t0 = time.monotonic()
    e0 = int(ssh("date +%s")[1])
    load = (r'for c in 1 2 3 4; do on -p 63f sh -c "s=\$(date +%s); i=0; while [ \$i -lt 600000 ]; do i=\$((i + 1)); '
            r'done; echo \$s \$(date +%s) >> ' + done + r'" & done; wait')
    ssh(f"(nohup sh -c '{load}' > /dev/null 2>&1 < /dev/null &) > /dev/null 2>&1 < /dev/null")
    time.sleep(8)
    assert wait_for(lambda: len(ssh(f"cat {done}")[1].split()) == 8, 20, step=1), "the load did not end"
    e = ext(dvfs)
    t1 = time.monotonic()
    times = [tuple(map(int, line.split())) for line in ssh(f"cat {done}; rm -f {done}")[1].splitlines() if line.strip()]
    assert len(times) == 4, f"the load did not run on all 4 CPUs: {times}"
    assert all(b - a >= 2 and e0 <= a and b <= e0 + (t1 - t0) + 1 for a, b in times), (e0, times)
    assert max(a for a, b in times) < min(b for a, b in times), f"the loops did not run at the same time: {times}"
    print(f"tick_max_ms {e['tick_max_ms']} beat_gap_max_ms {e['beat_gap_max_ms']}")
    s0 = int(e["sample"])
    time.sleep(4)
    e = ext(dvfs)
    assert e["manager_pid"] == pid and "silent" not in log_since(mark), "the watchdog killed the manager"
    assert int(e["sample"]) - s0 >= 3, f"the samples did not go on after the load: {s0} -> {e['sample']}"


def test_stop_by_term(dvfs):
    """DM: with 2400 MHz held, stop's SIGTERM ends the manager by itself (no KILL after 10 s), which sets and reads
    back 1500 MHz; then the guardian's restore, and only after it, stop's own (the guardian seen as one, S-01). The
    manager is then started again (K-07, S-13)."""
    mark = f"=== test_stop_by_term {uuid.uuid4().hex[:8]}"
    ssh(f"(nohup sh -c 'sleep 60 | {dvfs}/dvfs_hold -level 0' > /dev/null 2>&1 < /dev/null &) > /dev/null 2>&1 < /dev/null")
    try:
        assert wait_for(lambda: hz() == 2400000000, 5), "the level was not held before the stop"
        mark_log(mark)
        rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop")
        assert rc == 0 and "stopped;" in out and "still running after 10 s" not in out, out
        log = log_since(mark)
        steps = re.findall(r"dvfsmgr: ended, rate 1500 MHz$|manager ended with 0|restore confirmed 1500 MHz|"
                           r"restored 1500 MHz", log, re.M)
        assert steps == ["dvfsmgr: ended, rate 1500 MHz", "manager ended with 0", "restore confirmed 1500 MHz",
                         "restored 1500 MHz", "restore confirmed 1500 MHz", "restored 1500 MHz"], log
        assert firmware_hz() == 1500000000
    finally:
        ssh("slay -f dvfs_hold >/dev/null 2>&1")
        start_again(dvfs)


def test_guardian_term(dvfs):
    """DM: with 2400 MHz held, a SIGTERM to the guardian (as a shutdown sends one to every process) ends the manager
    by its own SIGTERM (no KILL after 10 s), which sets 1500 MHz, restores once, and ends the guardian, so that no
    restore keeps a reboot waiting (two soft reboots with the manager running hung the Pi, 2026-12-11). The manager
    is then started again."""
    mark = f"=== test_guardian_term {uuid.uuid4().hex[:8]}"
    ssh(f"(nohup sh -c 'sleep 60 | {dvfs}/dvfs_hold -level 0' > /dev/null 2>&1 < /dev/null &) > /dev/null 2>&1 < /dev/null")
    try:
        assert wait_for(lambda: hz() == 2400000000, 5), "the level was not held before the SIGTERM"
        mark_log(mark)
        rc, out = ssh("rs kill -TERM $(rs cat /dev/shmem/dvfsmgr-guard.pid)")
        assert rc == 0, out
        def gone():
            st = ssh(f"rs sh {dvfs}/dvfsmgr.sh status")[1]
            return "dvfsmgr.sh: not running" in st and "guardian" not in st
        assert wait_for(gone, 30), "the manager or its guardian still runs 30 s after the guardian's SIGTERM"
        log = log_since(mark)
        # the manager's own line and the guardian's first can come in either order; then the one restore
        for line in ("=== SIGTERM to the guardian", "dvfsmgr: ended, rate 1500 MHz\n", "manager ended with 0",
                     "restore confirmed 1500 MHz"):
            assert line in log, f"no {line.strip()!r}: {log}"
        assert log.count("restored 1500 MHz") == 1 and "killed it" not in log, log
        assert firmware_hz() == 1500000000
    finally:
        ssh("slay -f dvfs_hold >/dev/null 2>&1")
        start_again(dvfs)


def test_status_texts_agree(dvfs):
    """DM01: /dev/dvfs, /dev/dvfs_ext and GETSTATUS give the same mode, level, rate and voltage."""
    rc, out = ssh(f"cd {dvfs} && ./dvfs_hold -read ext && echo === && ./dvfs_hold -read && echo === && "
                  f"./dvfs_hold -status")
    assert rc == 0, out
    e_txt, d_txt, s_txt = out.split("===")
    e = dict(l.split(" ", 1) for l in e_txt.strip().splitlines())
    s = dict(l.split(" ", 1) for l in s_txt.strip().splitlines())
    assert e["levels"] == ",".join(map(str, LEVELS))
    assert int(s["total_pwrlvl"]) == len(LEVELS)
    # the sample may move on between the three reads; mode and level do not at idle
    assert s["mode"] == ("0" if e["mode"] == "auto" else "1") and s["pwrlevl"] == e["level"], out
    assert f"* Level {e['level']}:" in d_txt and "Mode = Auto (0)" in d_txt, d_txt
    assert abs(int(s["freq"]) * 1000 - int(e["rate_hz"])) < 1e6, out
    assert int(s["volt"]) == int(e["volt_uv"]) or abs(int(s["volt"]) - int(e["volt_uv"])) < 20000, out
    assert re.search(r"^sample \d+$", d_txt, re.M) and e["firmware"] == "ok" and e["throttled"] == "0x0", out


def test_each_level_is_set_and_released(dvfs):
    """DM02: each level, held by a client, is the firmware's rate as set and as measured; its end returns to Auto."""
    for i, mhz in enumerate(LEVELS):
        rc, out = ssh(f"(sleep 4) | {dvfs}/dvfs_hold -level {i} & sleep 2.5; {dvfs}/dvfs_hold -read ext; "
                      f"vcmailbox 0x00030002 8 8 3 0; wait")
        assert rc == 0, out
        e = dict(l.split(" ", 1) for l in out.splitlines() if " " in l and not l.startswith("0x"))
        fw = [l.split() for l in out.splitlines() if l.startswith("0x")][0]
        assert int(fw[6], 16) == mhz * 1000000, f"the firmware's rate while held: {fw}"
        assert e["mode"] == "semi" and e["level"] == str(i), out
        assert int(e["rate_hz"]) == mhz * 1000000, out
        assert abs(int(e["measured_hz"]) - mhz * 1000000) < mhz * 10000, out   # within 1 %
    assert wait_for(lambda: ext(dvfs)["mode"] == "auto" and ext(dvfs)["controller_pid"] == "0", 4)


def test_requests_refused(dvfs):
    """DM15 and the request checks: manual mode is refused, a level outside the table is refused, a second client
    cannot take a level another holds, a minimum is refused outside Auto."""
    rc, out = ssh(f"printf 'mode 2\\nlevel 9\\nmode 7\\n' | {dvfs}/dvfs_hold -serve")
    assert rc == 0, out
    lines = out.strip().splitlines()
    assert lines[0].startswith("err") and "supported" in lines[0].lower(), lines   # ENOTSUP
    assert lines[1] == "err Invalid argument" and lines[2] == "err Invalid argument", lines
    rc, out = ssh(f"(sleep 4) | {dvfs}/dvfs_hold -level 3 & sleep 1.5; "
                  f"printf 'level 2\\nmin 0\\n' | {dvfs}/dvfs_hold -serve; wait")
    lines = [l for l in out.strip().splitlines() if l.startswith(("ok", "err"))]
    assert lines[0].startswith("err") and "busy" in lines[0].lower(), out   # EBUSY
    assert lines[1] == "err Permission denied", out   # EACCES: a minimum outside Auto
    assert wait_for(lambda: ext(dvfs)["mode"] == "auto", 4)


def test_serve_status_has_the_fan(dvfs):
    """The host panels' channel (dvfs_hold -serve): status's fan line carries the fan's level that dvfs_hold reads
    (the manager reports -1), as /dev/fan gives it, once its reader has read it (David, 2026-12-10)."""
    rc, out = ssh(f"(sleep 2; echo status) | {dvfs}/dvfs_hold -serve; echo devfan $(cat /dev/fan 2>/dev/null || echo -1)")
    assert rc == 0, out
    lines = out.strip().splitlines()
    fan = [l.split()[1] for l in lines if l.startswith("fan ")]
    dev = int(lines[-1].split()[1])
    assert len(fan) == 1 and "." in lines, out
    if dev < 0:
        pytest.skip("no fan driver on the target (/dev/fan)")
    assert 0 <= int(fan[0]) <= 255 and abs(int(fan[0]) - dev) <= 64, out   # the fan may step between the two reads


def test_quick_set_and_release(dvfs):
    """DM: one client asking for the lowest level, then the highest and the lowest at once (the last of them may be
    dropped by the 100 ms limit on client sets), about three times a second for about 9 s: the manager does not take
    that for a firmware that does not set 1500 MHz: it stays up, and the clock is at 1500 MHz afterwards (Y-01). On
    the Pi the requests are spaced by the firmware calls and the release was not seen dropped, so this keeps the
    behaviour but did not fail without the fix; the count itself is checked by core_test (DH11)."""
    mark = f"=== test_quick_set_and_release {uuid.uuid4().hex[:8]}"
    mark_log(mark)
    pid = ext(dvfs)["manager_pid"]
    # one client throughout, so that the lowest level stays wanted between its sets (Auto would follow the load)
    ssh(f"(i=0; while [ $i -lt 25 ]; do echo lowest; sleep 0.15; echo max; echo lowest; sleep 0.2; i=$((i + 1)); "
        f"done) | {dvfs}/dvfs_hold -serve > /dev/null")
    time.sleep(3)
    log = log_since(mark)
    assert ext(dvfs)["manager_pid"] == pid and "not reached" not in log and "ended with" not in log, log
    assert wait_for(lambda: hz() == 1500000000, 5), "the clock is not back at 1500 MHz"


def test_auto_follows_load(dvfs):
    """DM06: Auto goes to the top level under load on all four CPUs and back to the lowest after it. The loops end
    themselves after LOAD_S seconds."""
    assert wait_for(lambda: ext(dvfs)["level"] == "3", 10), "not at the lowest level at idle"
    busy = f"e=$(( $(date +%s) + {LOAD_S} )); while [ $(date +%s) -lt $e ]; do :; done"
    rc, out = ssh(f"for i in 1 2 3 4; do sh -c '{busy}' & done; sleep 4; {dvfs}/dvfs_hold -read ext; wait")
    assert rc == 0, out
    e = dict(l.split(" ", 1) for l in out.splitlines() if " " in l)
    assert e["level"] == "0" and int(e["rate_hz"]) == LEVELS[0] * 1000000, out
    assert max(int(x) for x in e["load"].split(",")) >= 80, out
    assert wait_for(lambda: ext(dvfs)["level"] == "3", 15), "Auto did not come back down after the load"


def test_minimum_holds_in_auto(dvfs):
    """DM: a client's minimum keeps Auto at or above it at idle, and its end lets Auto go down."""
    rc, out = ssh(f"(sleep 5) | {dvfs}/dvfs_hold -min 1 & sleep 3; {dvfs}/dvfs_hold -read ext; wait")
    e = dict(l.split(" ", 1) for l in out.splitlines() if " " in l)
    assert e["mode"] == "auto" and e["level"] == "1" and int(e["rate_hz"]) == LEVELS[1] * 1000000, out
    assert wait_for(lambda: ext(dvfs)["level"] == "3", 10)


def test_power_panel_shows(dvfs, tmp_path):
    """PP: the power panel comes up full screen with the manager's values (title bar colour, the Auto button lit)."""
    from PIL import Image
    rc, out = ssh(f"cd {dvfs} && (nohup ./power_panel 20 > pp.log 2>&1 < /dev/null &) > /dev/null 2>&1 < /dev/null; sleep 3; "
                  f"pidin -f an | grep -c '[p]ower_panel'")
    assert rc == 0 and out.strip().endswith("1"), out
    png = tmp_path / "panel.png"
    rc, out = run([sys.executable, str(TOOLS / "vnc_snapshot.py"), "-", "-", str(png)], timeout=60)
    ssh("slay -f power_panel")
    assert rc == 0, out
    im = Image.open(png).convert("RGB")
    assert im.getpixel((1000, 100)) == (0x0a, 0x3d, 0x62), "no title bar: the panel is not on the screen"
    # as power_panel.c lays it out on a 1920 x 1080 screen (the host panel's layout): the Auto button first in the row
    # of levels (BTN_Y 920), lit; the graph's grid lines at the top, middle and bottom of the plot (y 656, 768, 880),
    # the top and bottom ones labelled in grey; the right end of CPU0's bar (CPU_Y 536, unfilled below 97 per cent)
    assert im.getpixel((60, 930)) == (0x3f, 0xa9, 0xf5), "the Auto button is not lit in Auto"
    for gy in (656, 768, 880):
        assert im.getpixel((90, gy)) == (0x2a, 0x33, 0x40), f"no grid line at y {gy}"
    for ly in (626, 850):
        grey = [(x, y) for x in range(94, 400) for y in range(ly, ly + 30) if im.getpixel((x, y)) == (0x8a, 0x96, 0xa6)]
        assert grey, f"no scale label at y {ly}"
    assert im.getpixel((475, 560)) == (0x1b, 0x22, 0x2c), "no CPU bar under the tiles"


def test_power_panel_while_the_boot_start_is_pending(dvfs, tmp_path):
    """PP (David, 2026-12-07): with no manager, the panel says it is starting while this boot's start is pending (the
    flag of opticnerve_deploy.py boot on -dvfs reads pending: amber "DVFS Manager Starting"), and "No DVFS Manager"
    in red otherwise. The flag's content is put back, and the manager started again."""
    from PIL import Image
    flag = "/dev/shmem/opticnerve-dvfs-boot"
    rc, was = ssh(f"rs sh -c 'cat {flag} 2>/dev/null || echo none'")
    was = was.strip().splitlines()[-1] if was.strip() else "none"
    assert was in ("done", "marked", "none"), f"the boot start is not settled: {was}"
    rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop")
    assert rc == 0 and "stopped;" in out, out

    def shot(name):
        ssh(f"cd {dvfs} && (nohup ./power_panel 8 > pp.log 2>&1 < /dev/null &) > /dev/null 2>&1 < /dev/null; sleep 3")
        png = tmp_path / name
        rc, out = run([sys.executable, str(TOOLS / "vnc_snapshot.py"), "-", "-", str(png)], timeout=60)
        ssh("slay -f power_panel >/dev/null 2>&1")
        assert rc == 0, out
        im = Image.open(png).convert("RGB")
        return {im.getpixel((x, y)) for x in range(60, 700, 2) for y in range(200, 300, 2)}

    try:
        ssh(f"rs sh -c 'echo pending > {flag}'")
        assert (0xf5, 0xa6, 0x23) in shot("pending.png"), "no amber Starting text while the start is pending"
        ssh(f"rs sh -c 'echo done > {flag}'")
        assert (0xe5, 0x48, 0x4d) in shot("done.png"), "no red No DVFS Manager text once the start is done"
    finally:
        ssh(f"rs sh -c 'rm -f {flag}'" if was == "none" else f"rs sh -c 'echo {was} > {flag}'")
        start_again(dvfs)


@pytest.mark.watched
def test_power_panel_click(dvfs):
    """PP: a click on a level through the agent sets it and the panel holds it; the close X ends the hold."""
    rc, out = ssh(f"cd {dvfs} && (nohup ./power_panel 60 > pp.log 2>&1 < /dev/null &) > /dev/null 2>&1 < /dev/null; sleep 3")
    assert rc == 0, out
    try:
        # the buttons: Auto then the levels, one row 40 px in from the sides and 16 px apart at y 920..1016 of a
        # 1920 x 1080 screen, as power_panel.c layout_buttons() places them
        w = (1920 - 80 - 16 * len(LEVELS)) // (len(LEVELS) + 1)
        x = 40 + 2 * (w + 16) + w // 2   # the second level
        rc, out = run([sys.executable, str(TOOLS / "vnc_input.py"), "-", "-", f"click:{x},968",
                       "move:1000,600", "wait:2"], timeout=60)
        assert rc == 0, out
        e = ext(dvfs)
        assert e["mode"] == "semi" and e["level"] == "1" and e["controller_pid"] != "0", e
        rc, out = run([sys.executable, str(TOOLS / "vnc_input.py"), "-", "-", "click:1865,55", "wait:2"],
                      timeout=60)
        assert rc == 0, out
        assert wait_for(lambda: ext(dvfs)["mode"] == "auto" and ext(dvfs)["controller_pid"] == "0", 4)
    finally:
        ssh("slay -f power_panel >/dev/null 2>&1")


def test_thermal_cap(dvfs):
    """DM: with the cap set below the temperature at idle (-t 30,25), only the lowest level is allowed: a held top
    level is refused for temperature and the status says why. The manager is then started again as the module had it."""
    rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop && rs sh {dvfs}/dvfsmgr.sh start -l {','.join(map(str, LEVELS))} "
                  f"-t 30,25")
    assert rc == 0 and "started" in out, out
    try:
        assert wait_for(lambda: ext(dvfs).get("sample", "0") not in ("0", "1"), 5)
        rc, out = ssh(f"(sleep 4) | {dvfs}/dvfs_hold -level 0 & sleep 2.5; {dvfs}/dvfs_hold -read ext; wait")
        e = dict(l.split(" ", 1) for l in out.splitlines() if " " in l)
        assert e["mode"] == "semi" and e["level"] == "3" and e["semi_level"] == "0" \
            and "temperature" in e["lowest_only"].split(), out
        assert int(e["rate_hz"]) == LEVELS[-1] * 1000000 and e["allowed_from"] == "3", out
    finally:
        rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop && rs sh {dvfs}/dvfsmgr.sh start -l {','.join(map(str, LEVELS))}")
        assert rc == 0 and "started" in out, out


def hz():
    """The firmware's rate, or None when the read fails (inside wait_for)."""
    try:
        return firmware_hz()
    except AssertionError:
        return None


def test_watchdog_after_a_stop(dvfs):
    """DM: the manager stopped (SIGSTOP: alive, but no tick and no end of its own) while the top level is held: its
    heartbeat stops, and the guardian kills it 23 to 31 s after the stop (over 25 s of quiet, seen in 2 s passes, after
    a last beat up to 1 s before the stop) and sets 1500 MHz: still 2400 MHz with no kill at 18 s, 1500 MHz by 40 s.
    The Pi idles at 2400 MHz for about 30 s here. The manager is then started again as the module had it (K-02)."""
    marker = f"=== test_watchdog {uuid.uuid4().hex[:8]}"
    assert "silent" not in log_since(MODULE_MARK), "the watchdog killed a healthy manager earlier in the module (M-10)"

    def log():
        rc, out = ssh(f"rs sed -n '/{marker}/,$p' {LOG}")
        assert rc == 0 and marker in out, out
        return out
    try:
        ssh(f"(nohup sh -c 'sleep 60 | {dvfs}/dvfs_hold -level 0' > /dev/null 2>&1 < /dev/null &) "
            f"> /dev/null 2>&1 < /dev/null")
        assert wait_for(lambda: hz() == 2400000000, 5), "the level was not held before the stop"
        e = ext(dvfs)
        assert e["mode"] == "semi" and e["level"] == "0", e
        rc, out = ssh(f"rs sh -c 'echo \"{marker} at $(date +%s)\" >> {LOG}' && "
                      f"rs kill -STOP $(cat /dev/shmem/dvfsmgr-rpi5.pid) && echo stopped")
        t0 = time.monotonic()
        assert rc == 0 and "stopped" in out, out
        time.sleep(max(0.0, 18 - (time.monotonic() - t0)))
        # one call, the log first (not /dev/dvfs: a stopped manager cannot answer for its own path)
        rc, out = ssh(f"rs sed -n '/{marker}/,$p' {LOG}; echo ===; vcmailbox 0x00030002 8 8 3 0")
        assert "silent" not in out.split("===")[0] and "0x8f0d1800" in out, f"the watchdog fired before 18 s: {out}"
        assert wait_for(lambda: hz() == 1500000000 and "restored 1500 MHz" in log(),
                        40 - (time.monotonic() - t0), step=1), "the guardian did not restore 1500 MHz by 40 s"
        text = log()
        stopped_at = int(re.search(re.escape(marker) + r" at (\d+)", text).group(1))
        killed_at = int(re.search(r"manager silent for over 25 s \(sample \d+\) at (\d+)", text).group(1))
        assert 23 <= killed_at - stopped_at <= 31, f"the watchdog fired {killed_at - stopped_at} s after the stop"
    finally:
        # a watchdog that did not fire leaves the manager stopped at 2400 MHz: wake it and stop it
        ssh("rs kill -CONT $(cat /dev/shmem/dvfsmgr-rpi5.pid) 2>/dev/null; slay -f dvfs_hold >/dev/null 2>&1; "
            f"rs sh {dvfs}/dvfsmgr.sh stop")
        start_again(dvfs)


def test_fake_firmware(dvfs, dvfs_build):
    """DF: the manager built with a stand-in for vcmailbox (make fake; it never touches the firmware) in its own
    folder, the real manager stopped meanwhile:
    - a recorded call left by an earlier manager (a hanging stand-in) is killed by the restore, which then confirms;
    - calls that hang from the start: three in a row stall the firmware, and with the rate not 1500 MHz (nothing could
      set it) the manager ends itself (3); the guardian's restore is not confirmed while the calls hang, start and
      restore are refused meanwhile, and the restore is confirmed once the calls answer again (E-13, G-12, K-09, S-01);
    - a hanging call in the record, the manager killed with -9: the guardian's restore ends that call (S-03);
    - a restore left running (as a killed guardian leaves it): start refuses; a shell line that only names one does
      not count as one (AG-02, AG-05);
    - the record replaced under a running manager by root's record of another live call: the manager does not write
      over it, ends (3), and the guardian's restore ends that call (AE-03, AG-01);
    - a restore left as the guardian runs it (on -p 65f ... -r -f), held stopped: restore refuses, and stop waits for
      it and restores once it has ended (AG-02, AI-06, AI-07);
    - a pidin whose list has no procnto in it: start refuses, as not knowing whether a restore runs (AI-01); stop
      waits 60 s, then refuses while the guardian's pid file names a live process (AK-03, AM-03; with a pidin that
      fails only for that process while its list answers, that process is waited for as the guardian: AM-01, AO-01),
      and restores all the same with no guardian there (AI-06, AK-01, AM-02);
    - another user's process named dvfsmgr-rpi5 with -r is not taken for a restore (AI-05), nor are lines another
      user's argument with newlines in it makes in pidin's list, in either form, one naming that user's own process
      (AQ-01, AS-01), one naming the login's own held restore as root's, and one in the UA form last (AU-01);
    - root's record of another live call at the name, of another mode or of another size, under a running manager:
      not written over (AI-04, AQ-06).
    The module's manager is then started again. With three stops that wait 60 s each, it takes about 9 min."""
    f = fake_dir()
    mark = f"=== test_fake_firmware {uuid.uuid4().hex[:8]}"
    rc, out = ssh(f"rs sh {dvfs}/dvfsmgr.sh stop && rm -rf {f} && mkdir {f} && echo ok > {f}/mode && "
                  f"echo 2400000000 > {f}/rate")
    assert rc == 0 and "stopped;" in out, out
    try:
        build = dvfs_build / "build" / "aarch64le" / "fake"
        copy_to([str(build / "dvfsmgr-rpi5"), str(build / "vcmailbox"), str(dvfs_build / "qnx" / "dvfsmgr.sh")], f)
        mark_log(mark)
        # an orphaned call in the record, as an earlier manager would leave it
        rc, out = ssh(f"chmod 755 {f}/* && echo hang > {f}/mode && "
                      f"rs sh -c '{f}/vcmailbox 0x00030002 8 8 3 0 & echo $! > /dev/shmem/dvfsmgr-rpi5.calls'; "
                      f"sleep 1; echo ok > {f}/mode; rs {f}/dvfsmgr-rpi5 -r 2>&1; echo rc=$?; cat {f}/rate")
        assert "rc=0" in out and "restore confirmed 1500 MHz" in out, out
        assert out.split()[-1] == "1500000000", f"the rate was not set: {out}"
        assert procs("dvfsfake/vcmailbox") == 0, "the orphan was not ended"
        # the stall
        def guardian_gone():
            return ssh("rs sh -c 'test -e /dev/shmem/dvfsmgr-guard.pid'")[0] != 0

        rc, out = ssh(f"echo 2400000000 > {f}/rate && echo hang > {f}/mode && rs sh {f}/dvfsmgr.sh start")
        assert "started" in out, out
        assert wait_for(lambda: "manager ended with 3" in log_since(mark), 30, step=2), log_since(mark)
        assert wait_for(lambda: "restore NOT confirmed" in log_since(mark), 15, step=1), log_since(mark)
        rc, out = ssh(f"cat {f}/rate; rs sh {f}/dvfsmgr.sh start; echo rc=$?; rs sh {f}/dvfsmgr.sh restore; echo rc=$?")
        assert out.split()[0] == "2400000000", f"the rate was set while every call hung: {out}"
        assert "already running" in out and "use stop" in out and out.count("rc=1") == 2, out
        ssh(f"echo ok > {f}/mode")
        assert wait_for(lambda: log_since(mark).count("restored 1500 MHz") >= 1 and guardian_gone(), 30, step=2), \
            log_since(mark)
        assert ssh(f"cat {f}/rate")[1].strip() == "1500000000"
        assert procs("dvfsfake/vcmailbox") == 0, "a stand-in call was left"
        # sets that are answered but do not take: 1500 MHz wanted and not reached after three, the end (3) (Y-04)
        mark1 = f"=== test_fake_firmware stick {uuid.uuid4().hex[:8]}"
        mark_log(mark1)
        rc, out = ssh(f"echo 2400000000 > {f}/rate && echo stick > {f}/mode && rs sh {f}/dvfsmgr.sh start")
        assert "started" in out, out
        assert wait_for(lambda: "manager ended with 3" in log_since(mark1), 20, step=1), log_since(mark1)
        assert "set three times and not reached" in log_since(mark1), log_since(mark1)
        assert wait_for(lambda: "restore NOT confirmed" in log_since(mark1), 15, step=1), log_since(mark1)
        ssh(f"echo ok > {f}/mode")
        assert wait_for(lambda: "restored 1500 MHz" in log_since(mark1) and guardian_gone(), 30, step=2), \
            log_since(mark1)
        assert ssh(f"cat {f}/rate")[1].strip() == "1500000000"
        # a call in the record when the manager is killed
        mark2 = f"=== test_fake_firmware kill {uuid.uuid4().hex[:8]}"
        mark_log(mark2)
        rc, out = ssh(f"echo 2400000000 > {f}/rate && echo hang > {f}/mode && rs sh {f}/dvfsmgr.sh start")
        assert "started" in out, out
        # a hanging call lives about 1 s before the manager kills it: the record is read, the manager killed and the
        # call looked at in one shell
        rc, out = ssh("rs sh -c 'i=0; while [ $i -lt 100 ]; do "
                      "c=$(grep -v \"^0*$\" /dev/shmem/dvfsmgr-rpi5.calls 2>/dev/null | head -1); [ -n \"$c\" ] && break; "
                      "sleep 0.1; i=$((i + 1)); done; kill -KILL $(cat /dev/shmem/dvfsmgr-rpi5.pid); "
                      "c=$(expr \"$c\" + 0); echo call=$c; pidin -p $c -f A'")
        m = re.search(r"call=(\d+)", out)
        assert m and int(m.group(1)) and "dvfsfake/vcmailbox" in out, f"the record does not name the call: {out}"
        call = m.group(1)
        assert wait_for(lambda: "manager ended with" in log_since(mark2), 10, step=1), log_since(mark2)
        assert wait_for(lambda: gone(call), 10, step=1), f"the guardian's restore did not end call {call}"
        ssh(f"echo ok > {f}/mode")
        assert wait_for(lambda: "restored 1500 MHz" in log_since(mark2) and guardian_gone(), 30, step=2), \
            log_since(mark2)
        assert ssh(f"cat {f}/rate")[1].strip() == "1500000000"
        # a restore left running: start refuses while it runs (its calls hang about 1 s each)
        rc, out = ssh(f"echo hang > {f}/mode; rs sh -c '{f}/dvfsmgr-rpi5 -r >/dev/null 2>&1 & sleep 0.3; "
                      f"sh {f}/dvfsmgr.sh start; echo rc=$?'")
        assert "a restore (dvfsmgr-rpi5 -r) is still running" in out and "rc=1" in out, out
        assert wait_for(lambda: procs("dvfsfake/dvfsmgr-rpi5") == 0, 15, step=1), "the restore did not end"
        # a shell line that names a restore is not one
        rc, out = ssh(f"echo ok > {f}/mode; rs sh -c ': dvfsmgr-rpi5 -r; sh {f}/dvfsmgr.sh restore; echo rc=$?'")
        assert "restored 1500 MHz" in out and "rc=0" in out, out
        # another user's process named dvfsmgr-rpi5 with -r (the login's own, held stopped) is no restore (AI-05), nor
        # a line that another user's argument with a newline in it makes in pidin's list (AQ-01), in the UA form, in the
        # aUA form naming the forger itself (AS-01) or the login's held restore as root's (AU-01: the uid is checked),
        # and in the UA form last (AU-01: pidin's first line for the forger is read, not its last)
        rc, out = ssh(f"echo hang > {f}/mode; {f}/dvfsmgr-rpi5 -r </dev/null >/dev/null 2>&1 & p=$!; sleep 0.3; "
                      f"kill -STOP $p; echo ok > {f}/mode; "
                      f"sh -c 'exec sh -c \"sleep 30; :\" \"$(printf \"a\\n0 %s/dvfsmgr-rpi5 -r\\n%s 0 %s/dvfsmgr-rpi5 -r"
                      f"\\n%s 0 %s/dvfsmgr-rpi5 -r\\n0 %s/dvfsmgr-rpi5 -r\" \"$1\" $$ \"$1\" \"$2\" \"$1\" \"$1\")\"' _ {f} $p "
                      f"</dev/null >/dev/null 2>&1 & "
                      f"q=$!; sleep 0.3; pidin -p $p -f A | grep -q 'dvfsmgr-rpi5 -r' && echo alive; "
                      f"rs pidin -f UA | grep -q '^0 {f}/dvfsmgr-rpi5 -r' && echo forged_ua; "
                      f"rs pidin -f aUA | grep -q \"^$q 0 {f}/dvfsmgr-rpi5 -r\" && echo forged_self; "
                      f"rs pidin -f aUA | grep -q \"^$p 0 {f}/dvfsmgr-rpi5 -r\" && echo forged_held; "
                      f"rs pidin -p $q -f UA | tail -1 | grep -q '^0 {f}/dvfsmgr-rpi5 -r' && echo forged_last; "
                      f"rs sh {f}/dvfsmgr.sh restore; "
                      f"echo rc=$?; kill -KILL $p $q; sleep 0.5; slay -f -s KILL vcmailbox >/dev/null 2>&1")   # its call
        assert all(k in out for k in ("alive", "forged_ua", "forged_self", "forged_held", "forged_last")), out
        assert "restored 1500 MHz" in out and "rc=0" in out, out
        # root's record of another live call put at the name under a running manager
        mark3 = f"=== test_fake_firmware foreign {uuid.uuid4().hex[:8]}"
        mark_log(mark3)
        rc, out = ssh(f"mkdir {f}/h && cp {f}/vcmailbox {f}/h/ && echo hang > {f}/h/mode && "
                      f"rs sh {f}/dvfsmgr.sh start")
        assert "started" in out, out
        # the record is made first, and put at the name while the manager is held stopped (AI-02)
        rc, out = ssh(f"rs sh -c '{f}/h/vcmailbox 0x00030002 8 8 3 0 </dev/null >/dev/null 2>&1 & p=$!; umask 077; "
                      f"{{ printf \"%010d\\n\" $p; i=0; while [ $i -lt 16 ]; do printf \"%010d\\n\" 0; "
                      f"i=$((i + 1)); done; }} > {f}/rec; m=$(cat /dev/shmem/dvfsmgr-rpi5.pid); sleep 1; kill -STOP $m; "
                      f"rm -f /dev/shmem/dvfsmgr-rpi5.calls; cat {f}/rec > /dev/shmem/dvfsmgr-rpi5.calls; kill -CONT $m; "
                      f"echo call=$p'")
        m = re.search(r"call=(\d+)", out)
        assert m, out
        call = m.group(1)
        assert wait_for(lambda: "names another process's calls" in log_since(mark3), 15, step=1), log_since(mark3)
        assert wait_for(lambda: "manager ended with 3" in log_since(mark3), 30, step=2), log_since(mark3)
        assert wait_for(lambda: gone(call), 30, step=2), f"the record was written over: call {call} not ended"
        assert wait_for(lambda: "restored 1500 MHz" in log_since(mark3) and guardian_gone(), 30, step=2), \
            log_since(mark3)
        # the same with the record readable by all (umask 022), and with one of another size (an extra line): not
        # written over either (AI-04, AQ-06)
        for umask, lines, mode in (("022", 16, "-rw-r--r--"), ("077", 17, "-rw-------")):
            mark4 = f"=== test_fake_firmware foreign {umask}-{lines} {uuid.uuid4().hex[:8]}"
            mark_log(mark4)
            rc, out = ssh(f"rs sh {f}/dvfsmgr.sh start")
            assert "started" in out, out
            rc, out = ssh(f"rs sh -c '{f}/h/vcmailbox 0x00030002 8 8 3 0 </dev/null >/dev/null 2>&1 & p=$!; "
                          f"umask {umask}; {{ printf \"%010d\\n\" $p; i=0; while [ $i -lt {lines} ]; do "
                          f"printf \"%010d\\n\" 0; i=$((i + 1)); done; }} > {f}/rec; "
                          f"m=$(cat /dev/shmem/dvfsmgr-rpi5.pid); sleep 1; kill -STOP $m; "
                          f"rm -f /dev/shmem/dvfsmgr-rpi5.calls; cat {f}/rec > /dev/shmem/dvfsmgr-rpi5.calls; "
                          f"kill -CONT $m; ls -l /dev/shmem/dvfsmgr-rpi5.calls; echo call=$p'")
            m = re.search(r"call=(\d+)", out)
            assert m and mode in out, out
            call = m.group(1)
            assert wait_for(lambda: "names another process's calls" in log_since(mark4), 15, step=1), log_since(mark4)
            assert wait_for(lambda: "manager ended with 3" in log_since(mark4), 30, step=2), log_since(mark4)
            assert wait_for(lambda: gone(call), 30, step=2), f"the record was written over: call {call} not ended"
            assert wait_for(lambda: "restored 1500 MHz" in log_since(mark4) and guardian_gone(), 30, step=2), \
                log_since(mark4)
        # a restore in the guardian's form, held stopped: restore refuses; stop waits for it, then restores
        rc, out = ssh(f"echo hang > {f}/mode; rs sh -c 'on -p 65f {f}/dvfsmgr-rpi5 -r -f </dev/null >/dev/null 2>&1 & "
                      f"sleep 0.5; slay -f -s STOP dvfsmgr-rpi5'; echo ok > {f}/mode; "
                      f"rs sh {f}/dvfsmgr.sh restore; echo rc=$?; rm -f {f}/stop.out; "
                      f"(rs sh {f}/dvfsmgr.sh stop > {f}/stop.out 2>&1 </dev/null &) >/dev/null 2>&1 </dev/null; "
                      f"sleep 5; echo waited:; cat {f}/stop.out; rs slay -f -s CONT dvfsmgr-rpi5")
        assert "a restore (dvfsmgr-rpi5 -r) is still running" in out and "rc=1" in out, out
        assert "waited:" in out and "stopped" not in out.split("waited:")[1], f"stop did not wait: {out}"
        assert wait_for(lambda: "stopped;" in ssh(f"cat {f}/stop.out")[1], 70, step=2), ssh(f"cat {f}/stop.out")[1]
        assert wait_for(lambda: procs("dvfsfake/dvfsmgr-rpi5") == 0, 15, step=1), "the restore did not end"
        # a pidin whose list has no procnto in it: whether a restore runs is not known, and start refuses
        rc, out = ssh(f"mkdir -p {f}/np && printf '#!/bin/sh\\necho Arguments\\n' > {f}/np/pidin && "
                      f"chmod 755 {f}/np/pidin && rs sh -c 'PATH={f}/np:$PATH sh {f}/dvfsmgr.sh start; echo rc=$?'")
        assert "pidin did not answer" in out and "rc=1" in out, out
        assert not ssh("test -e /dev/dvfs")[0] == 0, "a manager was started"
        # the guardian's pid file naming a live process (a root sleep 271 stands for the guardian): stop refuses
        rc, out = ssh(f"echo 2400000000 > {f}/rate; rs sh -c 'sleep 271 </dev/null >/dev/null 2>&1 & "
                      f"echo $! > /dev/shmem/dvfsmgr-guard.pid; PATH={f}/np:$PATH sh {f}/dvfsmgr.sh stop; echo rc=$?; "
                      f"kill -KILL $(cat /dev/shmem/dvfsmgr-guard.pid); rm -f /dev/shmem/dvfsmgr-guard.pid'; cat {f}/rate",
                      timeout=150)
        assert "names a live process" in out and "rc=1" in out, out
        assert out.split()[-1] == "2400000000", f"the rate was set beside the guardian: {out}"
        # a pidin that fails for the process in the guardian's pid file while its list answers: that process is
        # taken for the guardian (AM-01, AO-01)
        rc, out = ssh(f"rs /proc/boot/pidin -f A | grep -q procnto && echo real_pidin; "
                      f"mkdir -p {f}/pf && printf '#!/bin/sh\\ncase \" $* \" in *\" -p \"*) exit 1 ;; esac\\n"
                      f"exec /proc/boot/pidin \"$@\"\\n' > {f}/pf/pidin && chmod 755 {f}/pf/pidin && "
                      f"rs sh -c 'sleep 271 </dev/null >/dev/null 2>&1 & "
                      f"echo $! > /dev/shmem/dvfsmgr-guard.pid; PATH={f}/pf:$PATH sh {f}/dvfsmgr.sh stop; echo rc=$?; "
                      f"kill -KILL $(cat /dev/shmem/dvfsmgr-guard.pid); rm -f /dev/shmem/dvfsmgr-guard.pid'; cat {f}/rate",
                      timeout=150)
        assert "real_pidin" in out and "still live after 60 s" in out and "rc=1" in out, out
        assert out.split()[-1] == "2400000000", f"the rate was set beside the guardian: {out}"
        # no guardian: stop waits 60 s for pidin, then restores all the same
        t0 = time.monotonic()
        rc, out = ssh(f"rs sh -c 'PATH={f}/np:$PATH sh {f}/dvfsmgr.sh stop; echo rc=$?'; cat {f}/rate", timeout=150)
        took = time.monotonic() - t0
        assert "pidin did not answer: restoring all the same" in out and "stopped;" in out and "rc=0" in out, out
        assert out.split()[-1] == "1500000000", f"the rate was not restored: {out}"
        assert took >= 55, f"stop did not wait for pidin: {took:.0f} s"
    finally:
        # a restore a failure left held stopped is let go and, with the foreign record's hanging stand-in, ended:
        # either would keep start refusing (AI-03, AK-02)
        # (the stand-in firmware answering first, so that the restore let go ends its calls; AM-05), and a stand-in
        # guardian a failure left is ended with its pid file
        ssh(f"echo ok > {f}/mode; slay -f -s KILL vcmailbox >/dev/null 2>&1; rs sh -c 'slay -f -s CONT dvfsmgr-rpi5 >/dev/null 2>&1; sleep 2; "
            "pidin -f aA | while read -r p a b _; do case $p in \"\" | 0* | *[!0-9]*) continue ;; esac; "
            "case \"$a $b\" in */dvfsfake/h/vcmailbox*|*/dvfsfake/dvfsmgr-rpi5\" -r\"*|\"sleep 271\"|*/sleep\" 271\") "
            "kill -KILL $p ;; esac; "
            "done; sleep 1; g=$(cat /dev/shmem/dvfsmgr-guard.pid 2>/dev/null); "
            "[ -n \"$g\" ] && ! kill -0 $g 2>/dev/null && rm -f /dev/shmem/dvfsmgr-guard.pid'")
        # a fake guardian still there after a minute is ended, and its manager before its pid file goes, before their
        # folder goes; the module's manager is started again before anything is asserted (V-11, Y-07)
        ssh(f"echo ok > {f}/mode; test -e /dev/dvfs && rs sh {f}/dvfsmgr.sh stop; "
            f"i=0; while rs sh -c 'test -e /dev/shmem/dvfsmgr-guard.pid' && [ $i -lt 30 ]; do sleep 2; i=$((i+1)); done; "
            f"g=$(rs cat /dev/shmem/dvfsmgr-guard.pid 2>/dev/null); "
            f"[ -n \"$g\" ] && rs pidin -p $g -f A | grep -q 'dvfsfake/dvfsmgr.sh guard' && "
            f"{{ rs kill -KILL $g; m=$(rs cat /dev/shmem/dvfsmgr-rpi5.pid 2>/dev/null); "
            f"[ -n \"$m\" ] && rs pidin -p $m -f A | grep -q 'dvfsfake/dvfsmgr-rpi5' && rs kill -KILL $m; "
            f"rs rm -f /dev/shmem/dvfsmgr-guard.pid /dev/shmem/dvfsmgr-rpi5.pid; }}; "
            f"rm -rf {f}")
        try:
            left, rate = procs("dvfsfake/"), firmware_hz()
        finally:
            start_again(dvfs)
        assert left == 0, "a fake manager, guardian or call was left"
        assert rate == 1500000000


def test_restore_after_a_kill(dvfs):
    """DM: the manager killed with -9 (no chance to restore itself) while a level above the lowest is held:
    dvfsmgr.sh's shell sets 1500 MHz. Last in the module: the manager is gone afterwards."""
    rc, out = ssh(f"(sleep 30) | {dvfs}/dvfs_hold -level 0 & sleep 2; vcmailbox 0x00030002 8 8 3 0; "
                  f"rs slay -s KILL dvfsmgr-rpi5; sleep 6; slay -f dvfs_hold >/dev/null 2>&1; echo done")
    assert "0x8f0d1800" in out, f"the level was not held before the kill: {out}"   # 2,400,000,000
    assert firmware_hz() == 1500000000, "the clock was not restored after the manager was killed"
