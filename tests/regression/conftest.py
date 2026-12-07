"""Shared helpers for the OpticNerve regression tests (tests/regression/README.md).

The host tests run every script in a sandbox: an environment that holds only what the test gives it, a home folder
of their own, a settings file of their own (ON_CONFIG), and stand-in `ssh`, `scp` and `notify-send` first on PATH
that only print what they were asked. So this host's settings and passwords never decide a result, nothing is
written to the real home, and a script that should have refused but didn't cannot reach the target.

The target's tests (marker `pi`) run only with --pi, and use the real settings, as a person running the scripts would.
"""
from __future__ import annotations

import atexit
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "host" / "tools"
sys.path.insert(0, str(TOOLS))


def find_sh():
    """A POSIX sh: /bin/sh (dash on Ubuntu) on Linux and macOS, Git's sh on Windows (not WSL's bash in System32)."""
    if os.name != "nt":
        return "/bin/sh"
    for c in (shutil.which("sh"), r"C:\Program Files\Git\usr\bin\sh.exe", r"C:\Program Files\Git\bin\sh.exe"):
        if c and Path(c).is_file() and "system32" not in c.lower():
            return c
    return None


SH = find_sh()
if os.name == "nt" and SH:
    # Git's tools (tr, sed, grep, ssh, scp...) first on PATH, also when pytest runs from PowerShell or cmd, whose PATH
    # has only Git\cmd: without them the scripts fall back silently, and Windows' own ssh cannot run pi_askpass.sh.
    os.environ["PATH"] = str(Path(SH).parent) + os.pathsep + os.environ["PATH"]


def find_java(tool="java"):
    """java or javac: on PATH, else next to ON_JAVA from the environment, else the PoC tester's JDK 17."""
    found = shutil.which(tool)
    if found:
        return found
    for j in (os.environ.get("ON_JAVA"), str(Path.home() / "opticnerve-work/jdk/jdk17/bin/java")):
        if j and (Path(j).parent / tool).is_file():
            return str(Path(j).parent / tool)
    return None


JAVA = find_java()

# The sandbox: a home folder and the stand-in commands, one per test session
SANDBOX = Path(tempfile.mkdtemp(prefix="on-regression-"))
# also when no session runs (--help, a usage error); only in this process, not in a child forked from it
atexit.register(lambda pid=os.getpid(): os.getpid() == pid and shutil.rmtree(SANDBOX, ignore_errors=True))
HOME = SANDBOX / "home"
STUBS = SANDBOX / "bin"
HOME.mkdir()
STUBS.mkdir()
for name in ("ssh", "scp", "notify-send"):
    f = STUBS / name
    f.write_text('#!/bin/sh\necho "' + name + ' $*"\n', newline="\n")
    f.chmod(0o755)


def clean_env(**extra):
    """The sandbox environment: the stand-ins first on PATH, the sandbox home, a display that does not exist, and
    only what Windows needs to start programs and find Python's packages; plus EXTRA."""
    if not (STUBS / "ssh").is_file():   # a second pytest.main in one process keeps the first's test modules
        raise RuntimeError(f"the sandbox {SANDBOX} is gone: its session has ended")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA",
                                      "PATHEXT", "COMSPEC") if k in os.environ}
    env["PATH"] = str(STUBS) + os.pathsep + env["PATH"]
    env.update(HOME=str(HOME), USERPROFILE=str(HOME), DISPLAY=":99")
    env.update({k: str(v) for k, v in extra.items()})
    return env


def run(args, env=None, timeout=120, cwd=ROOT, input=None):
    """Runs ARGS and returns (exit status, stdout + stderr). Past TIMEOUT, or on any other exception while it waits
    (on POSIX pytest_configure turns SIGHUP and SIGTERM into one when they are at their default), it ends
    ARGS's process group (POSIX) or job (Windows), then raises: subprocess.run ends only ARGS, and on Windows then
    waits for its pipes, which a child it started (ssh) keeps open. What escapes: a descendant that leaves the group
    (setsid); all but ARGS on Windows if the job could not be made or ARGS not put in it; everything if pytest is
    ended by a signal it does not catch (SIGKILL, SIGQUIT, SIGUSR1, SIGALRM...) or on Windows by TerminateProcess
    (the job does not end its processes when it is closed); and a command it ran on the target over ssh."""
    job = None
    if os.name == "nt":   # a job holds what ARGS starts, also what Git's sh starts outside the parent chain (ssh)
        import ctypes
        k32 = ctypes.WinDLL("kernel32")
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        job = k32.CreateJobObjectW(None, None)
    try:
        # on POSIX a session of its own, so that its process group is ARGS and all it started
        p = subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.PIPE if input is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                             errors="replace", start_new_session=os.name != "nt")
        # assigned once started (Popen cannot start it suspended); sh starts ssh only after that
        if job and not k32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(p._handle))):
            k32.CloseHandle(ctypes.c_void_p(job))
            job = None
        try:
            out, err = p.communicate(input, timeout=timeout)
        except BaseException:
            if job:
                k32.TerminateJobObject(ctypes.c_void_p(job), 1)
            elif os.name != "nt":
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
            p.kill()
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            raise
    finally:
        if job:
            k32.CloseHandle(ctypes.c_void_p(job))
    return p.returncode, out + err


@pytest.fixture
def no_settings(tmp_path):
    """A sandbox whose settings file does not exist: only the built-in defaults apply."""
    return clean_env(ON_CONFIG=tmp_path / "none.env")


@pytest.fixture
def safe_target(tmp_path):
    """A sandbox whose settings point every address at a closed port on 127.0.0.1, for tests of scripts that must
    refuse before they connect: if one ever does connect, it reaches nothing."""
    f = tmp_path / "safe.env"
    f.write_text("ON_HOST='127.0.0.1'\nON_VNC_PORT='1'\nON_SSH_PORT='1'\n")
    return clean_env(ON_CONFIG=f)


@pytest.fixture
def need_sh():
    if not SH:
        pytest.skip("no POSIX sh on this host")
    return SH


@pytest.fixture(scope="session")
def agent_build(tmp_path_factory):
    """The agent built for aarch64le in a scratch copy of agent/; the folder holding the binaries. On a host without
    the QNX SDP (macOS), the prebuilt binaries in ON_AGENT_BUILD instead, if they are a recorded build."""
    sdp = Path(os.environ.get("QNX_SDP_DIR") or Path.home() / "qnx805")
    if not (sdp / "qnxsdp-env.sh").is_file() or not SH:
        import hashlib, json, on_env
        on_env.load()
        pre = os.environ.get("ON_AGENT_BUILD")
        if not pre:
            pytest.skip(f"no QNX SDP at {sdp} (set QNX_SDP_DIR) and no prebuilt agent (ON_AGENT_BUILD)")
        names = ("opticnerve", "demo_panel", "core_test", "launch_panel")   # launch_panel: recorded builds since ON-AG-003
        got = {n: hashlib.sha256((Path(pre) / n).read_bytes()).hexdigest() for n in names if (Path(pre) / n).is_file()}
        golden = json.loads((Path(__file__).parent / "golden" / "agent_build.json").read_text())
        assert any(e["aarch64le"] == got for e in golden.values()), f"{pre} is not a recorded build: {got}"
        return Path(pre)
    work = tmp_path_factory.mktemp("agent")
    shutil.copytree(ROOT / "agent", work / "agent", ignore=shutil.ignore_patterns("build"))
    env = dict(os.environ, QNX_SDP_DIR=str(sdp), WORK=str(work / "agent"))
    # bash on Linux: the SDP's qnxsdp-env.sh does not set PATH under dash; Git's sh on Windows (bash itself)
    shell = SH if os.name == "nt" else (shutil.which("bash") or SH)
    r = subprocess.run([shell, "-c", '. "$QNX_SDP_DIR/qnxsdp-env.sh" > /dev/null && make -C "$WORK" ARCH=aarch64le'],
                       env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    return work / "agent" / "build" / "aarch64le"


# The target's tests: only with --pi (a -m expression cannot turn them on by accident), and then a target that cannot
# be reached is a failure, not a skip: whoever asked for them is checking the target.
def pytest_addoption(parser):
    parser.addoption("--pi", action="store_true", help="also run the target's tests (marker pi): the Pi at ON_HOST")
    parser.addoption("--watched", action="store_true",
                     help="also run the tests that move the target's pointer or type (marker watched); with --pi")


def pytest_configure(config):
    # run() starts its commands in a session of their own, out of reach of the signals sent to pytest's group: SIGHUP
    # (a closed terminal or ssh session) and SIGTERM (timeout, a CI cancel) become KeyboardInterrupt, so that run()
    # ends them first (SystemExit would count as a test's failure and the session would go on). Only when they are
    # at their default: one that is ignored (nohup ignores SIGHUP) or already handled is left as it is, for pytest
    # and for what run() starts.
    if os.name != "nt":
        def interrupt(signum, frame):
            raise KeyboardInterrupt(signal.Signals(signum).name)
        for s in (signal.SIGHUP, signal.SIGTERM):
            if signal.getsignal(s) is signal.SIG_DFL:
                signal.signal(s, interrupt)


def pytest_collection_modifyitems(config, items):
    out = [i for i in items if (i.get_closest_marker("pi") and not config.getoption("--pi")) or
           (i.get_closest_marker("watched") and not config.getoption("--watched"))]
    if out:
        config.hook.pytest_deselected(items=out)
        items[:] = [i for i in items if i not in out]


@pytest.fixture(scope="session")
def target():
    import on_env
    on_env.load()
    missing = [v for v in ("ON_LOGIN_PASSWORD", "ON_VNC_PASSWORD") if not os.environ.get(v)]
    if missing:
        pytest.fail(f"set {', '.join(missing)} (environment or settings file) for the target's tests")
    if not SH:
        pytest.fail("no POSIX sh on this host")
    rc, out = run([SH, str(TOOLS / "pi_ssh.sh"), "uname -n"], timeout=30)
    if rc:
        pytest.fail(f"the target does not answer over SSH ({on_env.ssh_host()}:{os.environ['ON_SSH_PORT']}): {out[-200:]}")
    return {"host": os.environ["ON_HOST"], "vnc_port": int(os.environ["ON_VNC_PORT"]), "name": out.strip()}


def pi_ssh(commands, timeout=120):
    return run([SH, str(TOOLS / "pi_ssh.sh"), commands], timeout=timeout)


DVFS_BOOT, BOOT_SH = "/dev/shmem/opticnerve-dvfs-boot", "/data/opticnerve/etc/boot.sh"   # opticnerve_deploy.py's


def dvfs_boot_pending(secs=180):
    """Why this boot's start of the DVFS manager (opticnerve_deploy.py boot on -dvfs) is still pending, or None when
    it is not (no flag, or done or marked), waiting up to secs seconds for it (it comes about 131 s after boot, up
    to about 160 s with SD8): a test that stops or starts the manager meanwhile would race it (R-005 AG-05). A
    pending flag with no shell of boot.sh left (as the image's startup runs it: /bin/sh and its whole path) is stale
    (the start was ended) and not waited for. Read as root; a target that does not answer, or a flag that cannot be
    read, fails (V-09)."""
    shell = f"/bin/sh {BOOT_SH}"
    end = time.monotonic() + secs
    while True:
        rc, out = pi_ssh(f"rs sh -c 'if test -e {DVFS_BOOT}; then cat {DVFS_BOOT} || echo unreadable; "
                         "else echo none; fi'; rs pidin -f A; echo answered")
        lines = [l.strip() for l in out.splitlines()]
        if rc != 0 or not lines or lines[-1] != "answered" or lines[0] not in ("pending", "done", "marked", "none") \
                or not any("procnto" in l for l in lines):
            pytest.fail(f"the target did not say whether the DVFS manager's start at boot is pending: {out[-500:]}")
        if lines[0] != "pending":
            return None
        shells = [l for l in lines if l == shell]
        if not shells:
            return (f"{DVFS_BOOT} says pending, but no {shell} is left (a start that was ended): reboot, or remove "
                    "the file as root")
        if time.monotonic() >= end:
            return f"the DVFS manager's start at boot is still pending after {secs} s"
        time.sleep(5)


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_sessionfinish(session, exitstatus):
    # the innermost wrapper (trylast): pluggy skips the teardowns of old-style wrappers outside one that re-raises, as
    # terminalreporter's does in pytest 7.4. Around the implementations that tear down the remaining fixtures (also
    # after an interrupt), which use the sandbox, so that if one of them raises, the sandbox is still removed
    yield
    shutil.rmtree(SANDBOX, ignore_errors=True)
