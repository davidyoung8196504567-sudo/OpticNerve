"""The scripts' command lines: what "-", HOST:PORT and the default ports mean, and that each script refuses a wrong
parameter or a missing setting with a message, before it changes anything or reaches the network. Nothing here
leaves this host: the scripts run in the sandbox of conftest.py, whose stand-in ssh only prints where it would
connect, and the refusal tests point every address at a closed port on 127.0.0.1 (safe_target).
"""
import os
import re
import subprocess
import sys
import time

import pytest

from conftest import ROOT, run

TOOLS = ROOT / "host" / "tools"
POC = ROOT / "host" / "poc"


def py(*args, env):
    return run([sys.executable, *map(str, args)], env=env)   # not -I: the tools need the user's packages


@pytest.fixture
def poc_env(safe_target, tmp_path):
    """For the PoC scripts: the safe target, and logs in a scratch folder (poc-env.sh creates ON_LOGS)."""
    return dict(safe_target, ON_LOGS=str(tmp_path / "logs"), ON_JAVA=str(tmp_path / "no-java"))


# host/tools/on_env.py, the rules every Python tool uses
def test_vnc_address(monkeypatch, tmp_path):
    import os
    import on_env
    # an environment of its own, so the real settings are neither read nor left behind in this process
    monkeypatch.setattr(os, "environ", {"ON_CONFIG": str(tmp_path / "x.env")})
    (tmp_path / "x.env").write_text("ON_HOST='10.9.8.7'\nON_VNC_PORT='5999'\n")
    on_env.load()
    assert on_env.vnc_address("-", 5900) == ("10.9.8.7", 5999)
    assert on_env.vnc_address("h:7", 5900) == ("h", 7)
    assert on_env.vnc_address("h", 5900) == ("h", 5900)
    assert on_env.vnc_address("h", 5901) == ("h", 5901)


@pytest.mark.parametrize("tool,args", [
    ("vnc_snapshot.py", ["-", "-", "out.png"]),
    ("vnc_input.py", ["-", "-", "wait:0"]),
    ("vnc_rate.py", ["-", "-", "1"]),
    ("vnc_latency.py", ["-", "-"]),
])
def test_dash_password_needs_the_setting(tool, args, safe_target):
    rc, out = py(TOOLS / tool, *args, env=safe_target)
    assert rc != 0 and "set ON_VNC_PASSWORD" in out, out


# host/tools/opticnerve_deploy.py
def test_deploy_usage(safe_target):
    rc, out = py(TOOLS / "opticnerve_deploy.py", env=safe_target)
    assert rc != 0 and "install" in out and "undo" in out


def test_deploy_needs_the_login_password(safe_target):
    rc, out = py(TOOLS / "opticnerve_deploy.py", "status", env=safe_target)
    assert rc != 0 and "set ON_LOGIN_PASSWORD" in out, out


@pytest.mark.parametrize("option", ["-foreground", "-passfile=/x", "-port=abc", "-logintimeout=1234567", "; reboot"])
def test_deploy_refuses_options_serve_must_not_get(option, safe_target):
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused")
    rc, out = py(TOOLS / "opticnerve_deploy.py", "start", option, env=env)
    assert rc != 0 and "not a serve option" in out, out


def test_deploy_sd8_needs_dvfs(safe_target):
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused")
    rc, out = py(TOOLS / "opticnerve_deploy.py", "boot", "on", "-sd8", env=env)
    assert rc != 0 and "-sd8 needs -dvfs" in out, out


def test_deploy_dvfs_usage(safe_target):
    rc, out = py(TOOLS / "opticnerve_deploy.py", env=safe_target)
    assert "dvfs install [FOLDER]" in out and "dvfs undo" in out, out
    for args in (["remove"], ["undo", "--help"], ["undo", "x"], ["install", "a", "b"]):   # nothing runs on extra words
        rc, out = py(TOOLS / "opticnerve_deploy.py", "dvfs", *args, env=dict(safe_target, ON_LOGIN_PASSWORD="unused"))
        assert rc != 0 and "dvfs install [FOLDER]" in out, (args, out)


@pytest.mark.parametrize("gone,free", [(0, 0), (3, 3), (0, 2), (99, 99), (0, 99)])
def test_deploy_install_waits_for_the_panel(gone, free, need_sh, safe_target, tmp_path):
    """install's script for the target, run here with stand-in commands: nothing is changed while a launcher panel
    still runs (until GONE seconds) or its file is still busy (until FREE, on QNX later than GONE), and nothing at
    all when that does not end."""
    (tmp_path / "opticnerve").write_bytes(b"agent")
    (tmp_path / "launch_panel").write_bytes(b"panel")
    driver = ("import os, sys; sys.path.insert(0, sys.argv[1]); os.environ['ON_VNC_PASSWORD'] = 'x'\n"
              "import opticnerve_deploy as d\n"
              "d.copy = lambda *a: None\n"
              "d.remote = lambda s, **k: (print(s), sys.exit(0)) if 'passwd -passfile' in s else ''\n"
              "d.install(sys.argv[2])\n")
    rc, script = run([sys.executable, "-c", driver, str(TOOLS), str(tmp_path / "opticnerve")], env=safe_target)
    assert rc == 0 and "launch_panel" in script, script
    stubs = f"""n=0
sleep() {{ n=$((n + 1)); }}
rs() {{
    case "$1" in
    pidin) [ $n -ge {gone} ] || echo ' 1 bin/launch_panel' ;;
    sh) case "$3" in *'>> '*launch_panel*) [ $n -ge {free} ] ;; *) echo "did after $n: $*" ;; esac ;;
    *) echo "did after $n: $*" ;;
    esac
}}
printf() {{ :; }}; rm() {{ :; }}; sha256sum() {{ :; }}; ls() {{ :; }}
"""
    # the one redirection into the target's stage folder goes to the scratch folder instead
    script = re.sub(r"/data/home/\w+/\.opticnerve-stage/pw", (tmp_path / "pw").as_posix(), script)
    rc, out = run([need_sh, "-s"], env=safe_target, input=stubs + script)
    did = re.findall(r"did after (\d+): (.*)", out)
    if free == 99:
        assert rc != 0 and "nothing installed" in out and not did, out
    else:
        assert rc == 0 and any(c.startswith("cp ") and "bin/launch_panel" in c for _, c in did), out
        assert {int(n) for n, _ in did} == {free}, out


def test_deploy_dvfs_install_needs_a_build(safe_target, tmp_path):
    """dvfs install refuses a folder without make's files in dvfs/, before it needs the password or the target."""
    (tmp_path / "dvfsmgr-rpi5").write_bytes(b"x")
    rc, out = py(TOOLS / "opticnerve_deploy.py", "dvfs", "install", tmp_path, env=safe_target)
    assert rc != 0 and "not built: dvfs_hold, power_panel, dvfs_core_test" in out and "make in dvfs/" in out, out


UNDO_SCRIPT = """import sys, json; sys.path.insert(0, {tools!r}); import opticnerve_deploy as d
t = {t!r}
d.DEST, d.DVFS, d.DVFS_LOG, d.SD8_LOG = t + "/on", t + "/on/dvfs", t + "/dvfsmgr.log", t + "/sd8.log"
seen = []
def remote(script, check=True, timeout=120):
    seen.append(script)
    return "" if len(seen) < 3 else open(t + "/out").read().strip()
d.remote = remote
try:
    d.dvfs_undo()
except SystemExit as e:
    print("exit:", e)
open(t + "/undo.sh", "w", newline="\\n").write(seen[2])
"""


@pytest.mark.parametrize("stop_works", [False, True])
def test_deploy_dvfs_undo_deletes_nothing_when_the_stop_fails(stop_works, need_sh, safe_target, tmp_path):
    """dvfs undo's script on the target, run by the host's sh with a stand-in rs: when dvfsmgr.sh stop fails (a
    guardian still restoring, the rate not confirmed at 1500 MHz) nothing is deleted, so the guardian and the files
    that put the clock back stay; when it works, the folder and both logs go."""
    t = tmp_path.as_posix()
    (tmp_path / "on/dvfs/bin").mkdir(parents=True)
    (tmp_path / "on/dvfs/bin/dvfsmgr.sh").write_text("#!/bin/sh\n", newline="\n")
    os.chmod(tmp_path / "on/dvfs/bin/dvfsmgr.sh", 0o755)
    for log in ("dvfsmgr.log", "sd8.log"):
        (tmp_path / log).write_text("x")
    (tmp_path / "out").write_text("")
    rc, out = py("-c", UNDO_SCRIPT.format(tools=str(TOOLS), t=t), env=safe_target)
    assert rc == 0, out
    # rs: the stop exits as the case says, slay does nothing, the rest runs (rm, rmdir) on the test's folder
    rs = (f'rs() {{ case "$*" in *dvfsmgr.sh\\ stop) {"true" if stop_works else "false"} ;; slay*) true ;; '
          '*) "$@" ;; esac; }\n')
    (tmp_path / "run.sh").write_text(rs + (tmp_path / "undo.sh").read_text(), newline="\n")
    rc, out = run([need_sh, str(tmp_path / "run.sh")])
    if stop_works:
        assert rc == 0 and out.strip().endswith(f"{t}/on/dvfs gone"), out
        assert not (tmp_path / "on").exists() and not (tmp_path / "dvfsmgr.log").exists()
        assert not (tmp_path / "sd8.log").exists()
    else:
        assert rc != 0 and "dvfsmgr.sh stop failed: nothing deleted" in out, out
        assert (tmp_path / "on/dvfs/bin/dvfsmgr.sh").exists() and (tmp_path / "dvfsmgr.log").exists()


def test_deploy_dvfs_block_parses(need_sh, safe_target, tmp_path):
    """boot.sh's start of the DVFS manager (boot on -dvfs) parses; test_start_at_boot_hook checks the Pi's boot.sh
    against it."""
    rc, block = py("-c", f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import opticnerve_deploy as d; "
                   "print(d.dvfs_block(), end='')", env=safe_target)
    assert rc == 0 and re.search(r"dvfsmgr\.sh start -l 2400(,\d+)*,1500 >>", block), block
    (tmp_path / "block.sh").write_text(block, newline="\n")
    rc, out = run([need_sh, "-n", str(tmp_path / "block.sh")])
    assert rc == 0, out


@pytest.mark.parametrize("case,call,wait,sd8_says,started", [
    ("answers", "", "sleep 6", "sd8 done: 3 passes", True),
    ("slow", "sleep 0.4", "sleep 1", "sd8 stopped by the end of the wait", True),
    ("stalled", '[ -e "$0.stalled" ] || { touch "$0.stalled"; sleep 7; }', "sleep 1", "sd8 incomplete", False),
    ("wait fails", "", "false", "sd8 stopped by the end of the wait", False),
])
def test_deploy_dvfs_block_runs(case, call, wait, sd8_says, started, need_sh, safe_target, tmp_path):
    """The block run by the host's sh with stand-ins, scaled down (the wait 1 s, or 6 s where SD8 should end first; 3
    passes; a 3 s grace): it starts the manager after a wait that did not fail, once (a second run starts nothing),
    and not when the wait fails, or a firmware read does not end (only the first call stalls, for 7 s), when the
    reading is killed and writes nothing more; SD8 stops at the end of the wait, also one that failed, its record
    says how it ended, and its errors are in it; a stop file left from before and a folder at the flag's path are
    removed first; the flag says done at the end."""
    rc, block = py("-c", f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import opticnerve_deploy as d; "
                   "print(d.dvfs_block(), end='')", env=safe_target)
    assert rc == 0, block
    t = tmp_path.as_posix()
    tp = re.sub(r"^([A-Za-z]):/", lambda m: f"/{m.group(1).lower()}/", t)   # in a PATH: no drive colon (Git's sh)
    for d in ("dvfs/bin", "shm", "log"):
        (tmp_path / d).mkdir(parents=True)
    # the manager's start reports the PATH it was started with: the block's DVFS_START_ENV, its /usr/bin replaced
    # by a usrbin of the test's own (so the test needs no /usr/bin/sh: macOS has sh only in /bin)
    (tmp_path / "dvfs/bin/dvfsmgr.sh").write_text('#!/bin/sh\necho "manager $* PATH=$PATH"\n', newline="\n")
    (tmp_path / "usrbin").mkdir()
    (tmp_path / "usrbin/sh").write_text('#!/bin/sh\nexec /bin/sh "$@"\n', newline="\n")
    os.chmod(tmp_path / "usrbin/sh", 0o755)
    (tmp_path / "vc").write_text(f'#!/bin/sh\n{call}\necho "vc $*"\necho "vc error" >&2\n', newline="\n")
    for f in ("dvfs/bin/dvfsmgr.sh", "vc"):
        os.chmod(tmp_path / f, 0o755)
    (tmp_path / "dvfs/sd8").touch()
    (tmp_path / "dvfs/sd8-stop").touch()   # left from before: removed, or SD8 would read nothing
    (tmp_path / "shm/opticnerve-dvfs-boot").mkdir()   # not root's regular file: removed, or nothing would start
    for a, b in (("/data/opticnerve/dvfs", f"{t}/dvfs"), ("/dev/shmem", f"{t}/shm"), ("/data/var/log", f"{t}/log"),
                 ("/system/bin/vcmailbox", f"{t}/vc"), ("sleep 120", wait), ("-lt 30 ]", "-lt 3 ]"),
                 ("env PATH=/usr/bin:", f"env PATH={tp}/usrbin:"),
                 ("-lt 90", "-lt 3")):
        assert a in block, a
        block = block.replace(a, b)
    (tmp_path / "boot.sh").write_text(block, newline="\n")
    flag, sd8, mgr = tmp_path / "shm/opticnerve-dvfs-boot", tmp_path / "log/dvfs-sd8.log", tmp_path / "log/dvfsmgr.log"
    began = time.monotonic()
    for n in (1, 2):   # the second run, as by hand, finds the flag and starts nothing
        # not run(): its job object would end the block's background processes with the script
        r = subprocess.run([need_sh, str(tmp_path / "boot.sh")], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        end = time.monotonic() + 20
        while time.monotonic() < end and not (flag.is_file() and flag.read_text().strip() == "done"):
            time.sleep(0.2)
        assert flag.is_file() and flag.read_text().strip() == "done", case
    # a second start would come 1 s after the second run; the stalled call returns 7 s after the start, and a
    # reading that was not killed then writes on (its next pass by about 9 s); an SD8 that the failed wait did not
    # stop writes "sd8 done" at about 3 s
    time.sleep(max(2, {"stalled": 9.5, "wait fails": 4}.get(case, 0) - (time.monotonic() - began)))
    log = mgr.read_text() if mgr.exists() else ""
    assert log.count("manager start") == (1 if started else 0), log
    assert not started or re.search(rf"manager start -l 2400(,\d+)*,1500 PATH={re.escape(tp)}/usrbin:/proc/boot:/system/bin", log), log
    text = sd8.read_text()
    # its last word: no reading nor end after it (a stalled call that returns after the kill may log that its output
    # had nowhere to go)
    after = text.split(sd8_says, 1)[1].splitlines()[1:] if sd8_says in text else None
    assert after is not None and not [l for l in after if l.startswith("sd8") or re.match(r"\d+ \d+ ", l)], text
    assert case in ("stalled", "wait fails") or "vc error" in text, text
    assert not (tmp_path / "dvfs/sd8").exists() and not (tmp_path / "dvfs/sd8-stop").exists()


def test_deploy_netlog_block_runs(need_sh, safe_target, tmp_path):
    """boot.sh's network log run by the host's sh with stand-ins, the waits scaled down: a numbered file per boot (after
    000009 comes 000010: not octal), the newest 20 kept and other files left alone; the start order first, then the two
    passes to the end; a command that does not end (ifconfig, as with an io-sock that does not answer) is given up and
    named, and the ones after it still run. Then the system log's copies: replaced each time, the newest 5 kept, until a
    later run has begun a newer log."""
    rc, block = py("-c", f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import opticnerve_deploy as d; "
                   "print(d.netlog_block(), end='')", env=safe_target)
    assert rc == 0, block
    d, stand_ins = tmp_path / "netlog", tmp_path / "standins"
    tp = re.sub(r"^([A-Za-z]):/", lambda m: f"/{m.group(1).lower()}/", stand_ins.as_posix())   # as above
    d.mkdir()
    stand_ins.mkdir()
    for n in range(1, 10):
        (d / f"{n:06d}.log").write_text("old\n")
        (d / f"{n:06d}.syslog").write_text("old\n")
    (d / "notes.txt").write_text("kept\n")
    for name in ("slog2info", "gpio-rp1", "msix-rp1", "pidin", "ifconfig", "netstat", "arp", "sysctl", "ping", "sync"):
        says = "default 10.0.0.1 UG" if name == "netstat" else f"{name} says $*"
        (stand_ins / name).write_text(f"#!/bin/sh\n{'sleep 8' if name == 'ifconfig' else ''}\necho \"{says}\"\n",
                                      newline="\n")
        os.chmod(stand_ins / name, 0o755)
    for a, b in (("/data/opticnerve/var/netlog", d.as_posix()), ("PATH=/proc/boot:", f"PATH={tp}:/proc/boot:"),
                 ("for w in 60 240", "for w in 1 1"), ("-lt 10 ]", "-lt 2 ]"), ("tail -n +21", "tail -n +6"),
                 ("sleep 600", "sleep 1")):
        assert a in block, a
        block = block.replace(a, b)
    (tmp_path / "boot.sh").write_text(block, newline="\n")
    r = subprocess.run([need_sh, str(tmp_path / "boot.sh")], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=30)   # not run(): as in test_deploy_dvfs_block_runs
    assert r.returncode == 0, r.stdout + r.stderr
    log, end = d / "000010.log", time.monotonic() + 90
    while time.monotonic() < end and not (log.exists() and "netlog: end" in log.read_text()):
        time.sleep(0.5)
    text = log.read_text()
    assert "netlog: end" in text, text
    assert text.startswith("netlog: boot 000010: ") and text.index("says -b slm\n") < text.index("1 s later"), text
    assert text.count("## not ended after 10 s: ifconfig -v") == 2 and text.count("## not ended") == 2, text
    for said in ("gpio-rp1 says get 32", "msix-rp1 says 6", "sysctl says dev.cgem\n", "gateway 10.0.0.1",
                 "ping says -c 3 10.0.0.1"):
        assert text.count(said) == 2, (said, text)
    assert sorted(f.name for f in d.glob("*.log")) == [f"{n:06d}.log" for n in range(6, 11)]   # 5 kept here
    assert (d / "notes.txt").exists()
    copy = d / "000010.syslog"
    time.sleep(2)
    assert copy.read_text().startswith("syslog: boot 000010: ") and "slog2info says \n" in copy.read_text()
    assert sorted(f.name for f in d.glob("*.syslog")) == [f"{n:06d}.syslog" for n in range(6, 11)]
    copy.unlink()
    time.sleep(3)
    assert copy.exists()   # copied again
    (d / "000011.log").write_text("a later run\n")
    time.sleep(3)
    copy.unlink()
    time.sleep(3)
    assert not copy.exists()   # ended


@pytest.mark.parametrize("setting,args,starts_with", [("0", [], "-nopointer"), ("1", [], None), (None, [], None),
                                                       ("1", ["-nopointer"], "-nopointer")])
def test_deploy_start_pointer_setting(setting, args, starts_with, safe_target):
    """ON_AGENT_POINTER=0 starts the agent with the pointer arrow off; the default is on. The serve line is printed
    before anything reaches the (stand-in) target."""
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused")
    if setting is not None:
        env["ON_AGENT_POINTER"] = setting
    rc, out = py(TOOLS / "opticnerve_deploy.py", "start", *args, env=env)
    line = next((l for l in out.splitlines() if l.startswith("serve ")), "")
    assert line, out
    assert ("-nopointer" in line) == (starts_with is not None) and line.count("-nopointer") <= 1, line


@pytest.mark.parametrize("setting,args,starts_with", [("0", [], "-nomouse"), ("1", [], None), (None, [], None),
                                                       ("1", ["-nomouse"], "-nomouse")])
def test_deploy_start_mouse_setting(setting, args, starts_with, safe_target):
    """ON_AGENT_MOUSE=0 starts the agent with the mouse switch off (phase 2); the default is on."""
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused")
    if setting is not None:
        env["ON_AGENT_MOUSE"] = setting
    rc, out = py(TOOLS / "opticnerve_deploy.py", "start", *args, env=env)
    line = next((l for l in out.splitlines() if l.startswith("serve ")), "")
    assert line, out
    assert ("-nomouse" in line) == (starts_with is not None) and line.count("-nomouse") <= 1, line


@pytest.mark.parametrize("args", [["start"], ["mouse", "maybe"]])
def test_deploy_refuses_a_bad_mouse_setting(args, safe_target):
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused", ON_AGENT_MOUSE="yes")
    rc, out = py(TOOLS / "opticnerve_deploy.py", *args, env=env)
    assert rc != 0 and ("must be 0 or 1" in out or "mouse [on|off]" in out) and "serve " not in out, out


@pytest.mark.parametrize("args", [["start"], ["pointer", "maybe"]])
def test_deploy_refuses_a_bad_pointer_setting(args, safe_target):
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused", ON_AGENT_POINTER="yes")
    rc, out = py(TOOLS / "opticnerve_deploy.py", *args, env=env)
    assert rc != 0 and ("must be 0 or 1" in out or "pointer [on|off]" in out) and "serve " not in out, out


# host/tools/pi_ssh.sh and demo_panel.sh
# Where the scripts would connect: the sandbox's stand-in ssh prints its arguments
def test_pi_ssh_connects_to_the_ssh_host_and_port(need_sh, no_settings):
    env = dict(no_settings, ON_HOST="10.0.0.1", ON_SSH_HOST="jump", ON_SSH_PORT="2222", ON_LOGIN_PASSWORD="unused")
    rc, out = run([need_sh, str(TOOLS / "pi_ssh.sh"), "true"], env=env)
    assert rc == 0 and "-p 2222 qnxuser@jump sh -s" in out, out


def test_pi_ssh_follows_on_host_by_default(need_sh, no_settings):
    env = dict(no_settings, ON_HOST="10.0.0.1", ON_LOGIN_PASSWORD="unused")
    rc, out = run([need_sh, str(TOOLS / "pi_ssh.sh"), "true"], env=env)
    assert rc == 0 and "-p 22 qnxuser@10.0.0.1 sh -s" in out, out


@pytest.mark.parametrize("arg,want", [("10.0.0.9:2200", "-p 2200 qnxuser@10.0.0.9"), ("10.0.0.9", "-p 22 qnxuser@10.0.0.9"),
                                      ("-", "-p 2222 qnxuser@jump")])
def test_ssh_pi_host_and_port(arg, want, need_sh, poc_env):
    env = dict(poc_env, ON_SSH_HOST="jump", ON_SSH_PORT="2222")
    rc, out = run([need_sh, str(POC / "ssh-pi.sh"), arg, "true"], env=env)
    assert rc == 0 and want in out, out


def test_demo_panel_needs_the_login_password(need_sh, safe_target):
    rc, out = run([need_sh, str(TOOLS / "demo_panel.sh"), "status"], env=safe_target)
    assert rc == 1 and "set ON_LOGIN_PASSWORD" in out, out


@pytest.mark.parametrize("args,status,says", [(["start", "-x"], 1, "unknown option"), (["bogus"], 2, "start")])
def test_demo_panel_refuses(args, status, says, need_sh, safe_target):
    env = dict(safe_target, ON_LOGIN_PASSWORD="unused")
    rc, out = run([need_sh, str(TOOLS / "demo_panel.sh"), *args], env=env)
    assert rc == status and says in out, out


# host/poc
def test_sut_usage(need_sh, poc_env):
    rc, out = run([need_sh, str(POC / "sut.sh"), "bogus"], env=poc_env)
    assert rc == 2 and "sut.sh build" in out, out


def test_sut_install_checks_before_it_stops_anything(need_sh, poc_env):
    rc, out = run([need_sh, str(POC / "sut.sh"), "install"], env=poc_env)
    assert rc == 1 and "set ON_LOGIN_PASSWORD and ON_VNC_PASSWORD" in out, out


def test_install_shortcuts_refuses_an_unknown_option(need_sh, poc_env):
    rc, out = run([need_sh, str(POC / "install-shortcuts.sh"), "--remove"], env=poc_env)
    assert rc == 2 and "-remove" in out, out


@pytest.mark.parametrize("script", ["ide.sh", "run-test.sh", "viewer.sh"])
def test_poc_scripts_say_when_java_is_missing(script, need_sh, poc_env):
    rc, out = run([need_sh, str(POC / script)], env=poc_env, input="")
    assert rc == 1 and "no Java at" in out, out


def test_sut_refuses_a_prebuilt_agent_that_was_not_recorded(need_sh, poc_env, tmp_path):
    built = tmp_path / "prebuilt"
    built.mkdir()
    for f in ("opticnerve", "demo_panel"):
        (built / f).write_bytes(b"not the agent")
    env = dict(poc_env, ON_AGENT_BUILD=built, ON_LOGIN_PASSWORD="unused", ON_VNC_PASSWORD="unused")
    rc, out = run([need_sh, str(POC / "sut.sh"), "install"], env={k: str(v) for k, v in env.items()}, input="")
    assert rc == 1 and "not a recorded build" in out, out
    assert "ssh " not in out, "it went on to the target"


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_install_shortcuts(system, need_sh, poc_env, tmp_path):
    """In the sandbox's home: Linux launchers, or macOS .command files (a stand-in uname says which system)."""
    bin_ = tmp_path / "uname-bin"
    bin_.mkdir()
    (bin_ / "uname").write_text(f'#!/bin/sh\necho {system}\n', newline="\n")
    (bin_ / "uname").chmod(0o755)
    home = tmp_path / "home"
    env = dict(poc_env, HOME=str(home), USERPROFILE=str(home), PATH=str(bin_) + os.pathsep + poc_env["PATH"])
    rc, out = run([need_sh, str(POC / "install-shortcuts.sh")], env=env)
    assert rc == 0 and out.count("shortcut: ") == 6, out
    made = sorted(p.name for p in (home / "Desktop").iterdir())
    if system == "Darwin":
        assert "OculiX VNC viewer.command" in made and len(made) == 6, made
        text = (home / "Desktop" / "OculiX VNC viewer.command").read_text()
        assert "POC_HOLD=1 exec sh " in text and text.rstrip().endswith("host/poc/viewer.sh"), text
    else:
        assert "opticnerve-oculix-viewer.desktop" in made and len(made) == 6, made
        assert len(list((home / ".local/share/applications").iterdir())) == 6
    rc, out = run([need_sh, str(POC / "install-shortcuts.sh"), "-remove"], env=env)
    assert rc == 0 and list((home / "Desktop").iterdir()) == [], out


@pytest.fixture
def system(tmp_path):
    """Makes the PoC scripts see SYSTEM ("Linux x86_64", "Darwin arm64"): a stand-in uname, and a stand-in java."""
    def make(env, name):
        d = tmp_path / "sys-bin"
        d.mkdir(exist_ok=True)
        s, m = name.split()
        (d / "uname").write_text(f'#!/bin/sh\ncase $1 in -m) echo {m} ;; *) echo {s} ;; esac\n', newline="\n")
        (d / "uname").chmod(0o755)
        (d / "java").write_text("#!/bin/sh\nexit 0\n", newline="\n")
        (d / "java").chmod(0o755)
        return dict(env, PATH=str(d) + os.pathsep + env["PATH"], ON_JAVA=str(d / "java"))
    return make


def jar(path, *natives):
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("org/sikuli/ide/Sikulix.class", b"")
        for n in natives:
            z.writestr(n, b"")
    return path


LUX = ("linux-x86-64/libopencv_java4140.so", "linux-aarch64/libopencv_java4140.so")
MAC = ("darwin-aarch64/libopencv_java4140.dylib",)


@pytest.mark.parametrize("name,natives,ok", [
    ("Linux x86_64", LUX, True), ("Darwin arm64", LUX, False), ("Darwin arm64", MAC, True), ("Linux x86_64", MAC, False),
])
def test_need_opencv(name, natives, ok, need_sh, poc_env, system, tmp_path):
    env = system(dict(poc_env, ON_OCULIX_JAR=str(jar(tmp_path / "oculix.jar", *natives))), name)
    rc, out = run([need_sh, "-c", f'POC="{POC.as_posix()}"; . "$POC/poc-env.sh"; need_opencv && echo has-opencv'],
                  env=env)
    assert (rc == 0 and "has-opencv" in out) if ok else (rc == 1 and "has no OpenCV for this computer" in out), out


@pytest.mark.parametrize("script", ["ide.sh", "run-test.sh"])
def test_ide_and_run_test_refuse_a_jar_without_opencv(script, need_sh, poc_env, system, tmp_path):
    """What the M4 Pro met: a Linux-only jar on a Mac. Refused before anything starts, instead of "IDE starting"."""
    env = system(dict(poc_env, ON_OCULIX_JAR=str(jar(tmp_path / "oculix.jar", *LUX))), "Darwin arm64")
    rc, out = run([need_sh, str(POC / script)], env=env, input="")
    assert rc == 1 and "has no OpenCV for this computer (darwin-aarch64/)" in out and "starting" not in out, out
