"""The target's tests (marker `pi`, run with --pi): SSH, the agent, a frame, SSH through a port forward (SSH on another
address and port than VNC), the core's own test on the target, the robustness checks, the demo panel, the pointer
arrow and the launcher panel.

    python -m pytest --pi -m pi

None of them moves the target's pointer or types, except the pointer arrow test, the mouse hold test, the demo
panel's close X test and the launcher panel test, which are marked `watched` and run only with --watched as well (one
at a time, watched, when agreed). The first two connect a viewer that gets the arrow, so they take the target's own mouse from the person at
it for a few seconds:

    python -m pytest --pi --watched -m watched

They leave the target as they found it: the robustness checks, the demo panel test and the pointer arrow test skip,
rather than disturb, while any client is connected to the agent (also one still at its password prompt) or a panel
is running. The core test works in a folder of its own on the target and deletes it.
"""
import os
import shlex
import socket
import subprocess
import sys
import time
import uuid

import pytest

from conftest import ROOT, SH, TOOLS, dvfs_boot_pending, pi_ssh, run

pytestmark = pytest.mark.pi


def connected_clients():
    """The agent's slots that are in use: logged-in clients and connections still logging in."""
    rc, out = pi_ssh("/data/opticnerve/bin/opticnerve status")
    assert rc == 0, out
    return [line for line in out.splitlines() if line.startswith("slot ") and " free " not in line]


def askpass_env(**extra):
    return dict(os.environ, SSH_ASKPASS=str(TOOLS / "pi_askpass.sh"), SSH_ASKPASS_REQUIRE="force", DISPLAY="x",
                **extra)


def test_ssh(target):
    assert target["name"]


def test_agent_status(target):
    rc, out = run([sys.executable, str(TOOLS / "opticnerve_deploy.py"), "status"])
    assert rc == 0 and "version" in out and "pid" in out, out


def test_frame_from_the_settings(target, tmp_path):
    from PIL import Image
    png = tmp_path / "frame.png"
    rc, out = run([sys.executable, str(TOOLS / "vnc_snapshot.py"), "-", "-", str(png)], timeout=60)
    assert rc == 0 and "auth: OK" in out, out
    rc, status = pi_ssh("/data/opticnerve/bin/opticnerve status")
    w, h = Image.open(png).size
    assert f"{w}x{h}" in status, f"frame {w}x{h}; agent: {status[:200]}"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_ssh_through_a_port_forward(target):
    """Julien's case: SSH on another address and port than VNC. A forward 127.0.0.1:PORT -> the target's SSH."""
    import on_env
    port = free_port()
    fwd = subprocess.Popen(["ssh", "-N", "-o", "PubkeyAuthentication=no", "-o", "ExitOnForwardFailure=yes",
                            "-o", "StrictHostKeyChecking=accept-new", "-p", os.environ["ON_SSH_PORT"],
                            "-L", f"127.0.0.1:{port}:127.0.0.1:22",
                            f"{os.environ['ON_LOGIN_USER']}@{on_env.ssh_host()}"],
                           env=askpass_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):   # up to 10 s for the forward to listen
            if fwd.poll() is not None:
                pytest.fail(f"the forward ended: {fwd.stderr.read()[-500:]}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("the forward did not come up in 10 s")
        via = dict(os.environ, ON_SSH_HOST="127.0.0.1", ON_SSH_PORT=str(port))
        rc, out = run([SH, str(TOOLS / "pi_ssh.sh"), 'echo "$SSH_CONNECTION"'], env=via, timeout=60)
        assert rc == 0 and out.split()[:1] == ["127.0.0.1"], out   # it came in through the forward
        rc, out = run([sys.executable, str(TOOLS / "opticnerve_deploy.py"), "status"], env=via)
        assert rc == 0 and "version" in out, out
    finally:
        fwd.terminate()
        try:
            fwd.wait(10)
        except subprocess.TimeoutExpired:
            fwd.kill()
            fwd.wait(10)
        # pi_ssh.sh's accept-new recorded the target's key under this one-off port: take it out again
        subprocess.run(["ssh-keygen", "-R", f"[127.0.0.1]:{port}"], capture_output=True)
        old = os.path.expanduser("~/.ssh/known_hosts.old")
        if os.path.exists(old):
            os.remove(old)


@pytest.mark.slow
def test_core_test_on_the_target(target, agent_build):
    """The core's own test, built with the SDP here and run on the target, in a folder of its own."""
    import on_env
    user, work = os.environ["ON_LOGIN_USER"], f"ontest-{uuid.uuid4().hex[:12]}"
    rc, out = pi_ssh(f"mkdir {work}")   # not -p: a folder of that name must not exist already
    assert rc == 0, out
    try:
        r = subprocess.run(["scp", "-q", "-o", "PubkeyAuthentication=no", "-P", os.environ["ON_SSH_PORT"],
                            str(agent_build / "core_test"), f"{user}@{on_env.ssh_host()}:{work}/core_test"],
                           env=askpass_env(), capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr
        rc, out = pi_ssh(f"cd {work} && chmod 755 core_test && ./core_test", timeout=300)
        assert rc == 0, out[-2000:]
        assert " 0 failed" in out, out[-500:]
    finally:
        rc, out = pi_ssh(f"rm -r {work} && ! test -e {work}")
        assert rc == 0, f"could not remove {work} on the target: {out}"


@pytest.mark.slow
def test_robustness(target):
    if connected_clients():
        pytest.skip("a client is connected to the agent: the robustness checks fill every slot")
    rc, out = run([sys.executable, str(ROOT / "host/tests/robustness.py"), "-"], timeout=600)
    assert rc == 0, out[-3000:]


class Client:
    """A raw RFB client of the agent in its own pixel format (32 bpp, bytes B, G, R, 0), with a copy of the screen."""

    def __init__(self, target, encodings):
        import struct
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        except ImportError:  # cryptography < 43
            from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
        from cryptography.hazmat.primitives.ciphers import Cipher, modes

        def recvn(s, n):
            b = b""
            while len(b) < n:
                c = s.recv(n - len(b))
                if not c:
                    raise EOFError("closed")
                b += c
            return b

        def response(challenge):  # VncAuth: DES with each password byte's bits reversed
            pw = os.environ["ON_VNC_PASSWORD"].encode()
            key = bytes(int(f"{b:08b}"[::-1], 2) for b in pw.ljust(8, b"\0")[:8])
            enc = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()
            return enc.update(challenge) + enc.finalize()

        self.struct, self.recvn = struct, recvn
        self.s = socket.create_connection((target["host"], target["vnc_port"]), timeout=10)
        recvn(self.s, 12)
        self.s.sendall(b"RFB 003.008\n")
        recvn(self.s, recvn(self.s, 1)[0])
        self.s.sendall(bytes([2]))
        self.s.sendall(response(recvn(self.s, 16)))
        assert struct.unpack(">I", recvn(self.s, 4))[0] == 0, "login refused"
        self.s.sendall(bytes([1]))
        self.w, self.h = struct.unpack(">HH", recvn(self.s, 4))
        recvn(self.s, 16)
        recvn(self.s, struct.unpack(">I", recvn(self.s, 4))[0])
        self.s.sendall(struct.pack(">BxH", 2, len(encodings)) + b"".join(struct.pack(">i", e) for e in encodings))
        self.fb = bytearray(self.w * self.h * 4)

    def request(self, incremental):
        self.s.sendall(self.struct.pack(">BBHHHH", 3, incremental, 0, 0, self.w, self.h))

    def update(self, timeout):
        """Reads one FramebufferUpdate into the copy; returns its rectangles, or None if none came in time."""
        self.s.settimeout(timeout)
        try:
            t = self.recvn(self.s, 1)[0]
        except socket.timeout:
            return None
        finally:
            self.s.settimeout(10)
        assert t == 0, f"message type {t}"
        n = self.struct.unpack(">xH", self.recvn(self.s, 3))[0]
        rects = []
        for _ in range(n):
            x, y, w, h, enc = self.struct.unpack(">HHHHi", self.recvn(self.s, 12))
            assert enc == 0, f"encoding {enc}"
            data = self.recvn(self.s, w * h * 4)
            for j in range(h):
                at = ((y + j) * self.w + x) * 4
                self.fb[at:at + w * 4] = data[j * w * 4:(j + 1) * w * 4]
            rects.append((x, y, w, h))
        return rects

    def pixel(self, x, y):
        at = (y * self.w + x) * 4
        return tuple(self.fb[at:at + 3])


ARROW = ["X           ", "XX          ", "X.X         ", "X..X        ", "X...X       ", "X....X      ",
         "X.....X     ", "X......X    ", "X.......X   ", "X........X  ", "X.........X ", "X......XXXXX",
         "X...X..X    ", "X..XX..X    ", "X.X  X..X   ", "XX   X..X   ", "X     X..X  ", "      X..X  ",
         "       XX   "]


def shows_arrow(c, x0, y0):
    """1 if the client's copy holds the arrow, every one of its pixels, with its tip at x0,y0."""
    for j, row in enumerate(ARROW):
        for i, k in enumerate(row):
            if k != " " and c.pixel(x0 + i, y0 + j) != ((255, 255, 255) if k == "." else (0, 0, 0)):
                return 0
    return 1


def agent(command, root=False):
    rc, out = pi_ssh(f"{'rs ' if root else ''}/data/opticnerve/bin/opticnerve {command}")
    assert rc == 0, out
    return out


def status_value(status, name):
    line = next((l for l in status.splitlines() if l.startswith(name + " ")), None)
    return line.split(" ", 1)[1] if line else None


def arrow_slots(status):
    slots = [l for l in status.splitlines() if l.startswith("slot ") and " client " in l]
    return len(slots), sum(" arrow" in l for l in slots)


@pytest.mark.watched
def test_pointer_arrow(target):
    """ON-AG-001: a viewer (asks for Cursor, -239) is sent the arrow where the pointer went, soon after it stops, also
    when its queue was full while the pointer moved; a test tool (asks for none) is not; `opticnerve pointer off`
    takes it away and `on` brings it back; the status shows which client gets it. Moves the pointer by hand, and
    (phase 2) holds the target's own mouse while the viewer is connected."""
    if connected_clients():
        pytest.skip("a client is connected to the agent: this test moves the target's pointer")
    if "pointer on" not in agent("status"):
        pytest.skip("the agent's pointer arrow is off (opticnerve pointer on), or the agent predates it")
    sys.path.insert(0, str(TOOLS))
    from hand import Hand
    viewer, tool = Client(target, [0, -239]), Client(target, [0])
    try:
        for c in (viewer, tool):
            c.request(0)
            assert c.update(10), "no first frame"
        assert arrow_slots(agent("status")) == (2, 1), "one of the two clients should get the arrow"
        hand = Hand(viewer.s.sendall, viewer.w, viewer.h, f"{target['host']}:{target['vnc_port']}")

        def far_from(x0, y0):  # a target well away from where the hand is, so a move is a real glide
            return (400, 300) if abs(x0 - 400) + abs(y0 - 300) > 300 else (1300, 700)

        # 1. a move, then requests: the arrow at the final place, soon
        x, y = far_from(*hand.pos)
        hand.move(x, y)
        stopped = time.time()
        seen = None
        while time.time() - stopped < 5 and seen is None:
            viewer.request(1)
            rects = viewer.update(1) or []
            if any(rx <= x < rx + rw and ry <= y < ry + rh for rx, ry, rw, rh in rects) and shows_arrow(viewer, x, y):
                seen = time.time() - stopped
        assert seen is not None, "the viewer was not sent the arrow at the place the pointer stopped"
        assert seen < 0.3, f"the arrow at its final place came {seen:.2f} s after the pointer stopped"

        # 2. a slow reader: a whole frame queued and an incremental request waiting while the pointer moves; once the
        #    frame is read, the arrow at the final place follows without another request (the agent decides again
        #    when a queue empties)
        viewer.request(0)
        time.sleep(0.5)  # the whole frame is captured and queued first (a request in the same pass would be used up by it)
        viewer.request(1)
        x, y = far_from(x, y)
        hand.move(x, y)
        assert viewer.update(10), "no whole frame"
        drained = time.time()
        rects = viewer.update(2) or []
        late = time.time() - drained
        assert any(rx <= x < rx + rw and ry <= y < ry + rh for rx, ry, rw, rh in rects) or shows_arrow(viewer, x, y), \
            f"after the queue drained, no update with the arrow at {x},{y} within 2 s"
        assert shows_arrow(viewer, x, y) and late < 0.3, f"the arrow came {late:.2f} s after the queue drained"

        # 3. the test tool's frame has no arrow
        tool.request(0)
        assert tool.update(10), "no frame for the test tool"
        assert not shows_arrow(tool, x, y), "the test tool's frame has the arrow"

        # 4. the switch: off takes the arrow back from the viewer, on brings it back
        assert agent("pointer off", root=True).strip() == "pointer off"
        assert "pointer off" in agent("status") and arrow_slots(agent("status")) == (2, 0)
        viewer.request(1)
        viewer.update(2)
        assert not shows_arrow(viewer, x, y), "switched off: the viewer still shows the arrow"
        assert agent("pointer on", root=True).strip() == "pointer on"
        viewer.request(1)
        viewer.update(2)
        assert shows_arrow(viewer, x, y) and arrow_slots(agent("status")) == (2, 1), "switched on: no arrow"
    finally:
        agent("pointer on", root=True)  # as the test found it (it runs only when the arrow was on)
        viewer.s.close()
        tool.s.close()


def test_switches_need_root(target):
    """Setting the pointer arrow or the mouse switch needs root (both change what a person at the target gets);
    showing them does not. Changes nothing: the requests made as the login user are refused."""
    status = agent("status")
    if status_value(status, "mouse") is None:
        pytest.skip("the agent predates the mouse switch")
    for name in ("pointer", "mouse"):
        before = status_value(status, name)
        assert agent(name).strip() == f"{name} {before}", name
        try:
            rc, out = pi_ssh(f"/data/opticnerve/bin/opticnerve {name} {'off' if before == 'on' else 'on'}")
            assert rc != 0 and "not permitted" in out, out
            assert status_value(agent("status"), name) == before, f"{name} changed although the request was refused"
        finally:
            agent(f"{name} {before}", root=True)  # as found, should the refusal have failed


# Blocks that other work added to post_startup.sh after the agent's line, each from its first line to its last
# (docs/CONFIG_MANAGEMENT.md): the NVMe SSD, then the backup card's daily refresh. Anything else added fails the test.
POST_STARTUP_BLOCKS = (
    ("# NVMe SSD on the PCIe slot (2026-12-02).", "fi"),
    ("# OpticNerve backup card (2026-12-02):",
     "[ -f /data/opticnerve/backup/w7_backup_loop.sh ] && sh /data/opticnerve/backup/w7_backup_loop.sh >/dev/null 2>&1 &"),
    ("# Claude fleet peer at boot (David, 2026-12-13;",
     "(i=0; while [ ! -x /data/home/qnxuser/bin/claude-rc.sh ] && [ $i -lt 60 ]; do sleep 1; i=$((i + 1)); done; "
     "[ -x /data/home/qnxuser/bin/claude-rc.sh ] && su qnxuser -c /data/home/qnxuser/bin/claude-rc.sh) "
     "< /dev/null > /dev/null 2>&1 &"),
)


def without_known_blocks(lines):
    """lines without the POST_STARTUP_BLOCKS and without blank lines."""
    out, i = [], 0
    while i < len(lines):
        for first, last in POST_STARTUP_BLOCKS:
            if lines[i].startswith(first):
                i = lines.index(last, i) + 1
                break
        else:
            if lines[i].strip():
                out.append(lines[i])
            i += 1
    return out


def test_start_at_boot_hook(target):
    """`opticnerve_deploy.py boot on`: the image's post_startup.sh differs from its backup by our two lines only (and
    the POST_STARTUP_BLOCKS after them), before its last step, and still parses; boot.sh is root's, not writable by
    others, parses, and starts serve with the password file, and the launcher panel before it. Skips when the agent
    does not start at boot. Changes nothing."""
    post, backup, boot = "/system/etc/startup/post_startup.sh", "/system/etc/startup/post_startup.sh.orig-opticnerve", \
        "/data/opticnerve/etc/boot.sh"
    rc, out = pi_ssh(f"grep -c '^# OpticNerve agent at boot' {post}")
    if out.strip() == "0":
        pytest.skip("the agent does not start at boot (opticnerve_deploy.py boot on)")
    assert out.strip() == "1", out
    rc, out = pi_ssh(f"diff -u {backup} {post}")   # the image's diff is unified anyway
    added = without_known_blocks([l[1:] for l in out.splitlines() if l.startswith("+") and not l.startswith("+++")])
    assert added == ["# OpticNerve agent at boot (host/tools/opticnerve_deploy.py boot on|off)",
                     f"[ -x {boot} ] && {boot} &"], out
    assert not [l for l in out.splitlines() if l.startswith("-") and not l.startswith("---")], out
    rc, script = pi_ssh(f"cat {post}")
    before_last = without_known_blocks(script.splitlines())
    last = next(i for i, l in enumerate(before_last) if l.startswith("echo Process count"))
    assert before_last[last - 1].startswith(f"[ -x {boot} ]"), script   # just before the image's last step
    rc, out = pi_ssh(f"sh -n {post} && echo parses; ls -l {boot}; "
                     f"sh -n {boot} && echo parses; grep -c 'exec /data/opticnerve/bin/opticnerve serve "
                     f"-passfile=/data/opticnerve/etc/vncpasswd' {boot}")
    lines = out.splitlines()
    assert lines[0] == "parses" and lines[2] == "parses" and lines[3] == "1", out
    assert lines[1].startswith("-rwxr-xr-x") and " root root " in lines[1], out
    panel = ("cd / && LD_LIBRARY_PATH=/proc/boot:/system/lib:/system/lib/dll /data/opticnerve/bin/launch_panel -daemon "
             "< /dev/null >> /data/opticnerve/var/launch.log 2>&1) &")
    rc, out = pi_ssh(f"grep -n -e 'launch_panel; then$' -e 'launch_panel -daemon' -e '^cd / && exec ' {boot}")
    lines = out.splitlines()
    # the guard, the panel's whole command (in the background), then the agent
    assert len(lines) == 3 and lines[0].endswith("! pidin -f n | grep -q launch_panel; then") \
        and lines[1].split(":", 1)[1].strip() == panel and "exec " in lines[2], out
    rc, script = pi_ssh(f"cat {boot}")
    sys.path.insert(0, str(TOOLS))
    import opticnerve_deploy
    # the network log, when there (a boot.sh from before 2026-12-13 has none): as this checkout writes it
    if opticnerve_deploy.NETLOG in script:
        assert opticnerve_deploy.netlog_block() in script.replace("\r\n", "\n"), script
    # the DVFS manager's start (boot on -dvfs), when there: as this checkout writes it
    if any("dvfsmgr.sh start" in l for l in script.splitlines() if not l.lstrip().startswith("#")):
        assert opticnerve_deploy.dvfs_block() in script.replace("\r\n", "\n"), script
        # and what it did this boot: once the flag says done and the manager it started runs, dvfsmgr.sh knows its
        # guardian (under boot's own sh it did not: R-005 round 5)
        rc, out = pi_ssh(f"rs cat {opticnerve_deploy.DVFS_BOOT} 2>/dev/null; "
                         f"rs sh {opticnerve_deploy.DVFS}/bin/dvfsmgr.sh status")
        if out.startswith("done") and "dvfsmgr.sh: running" in out:
            assert "dvfsmgr.sh: guardian" in out, out


def test_mouse_not_held_without_a_viewer(target):
    """Phase 2: with no client that gets the arrow, the agent does not hold the target's own mouse."""
    status = agent("status")
    if status_value(status, "mouse") is None:
        pytest.skip("the agent predates the mouse switch")
    if arrow_slots(status)[1]:
        pytest.skip("a viewer that gets the arrow is connected")
    assert status_value(status, "mouse_held") == "0", status


@pytest.mark.watched
def test_mouse_held_while_a_viewer_is_connected(target):
    """Phase 2: a viewer that gets the arrow (asks for Cursor) makes the agent take the target's own mouse after about
    1 s; a test tool (asks for none) does not; `mouse off` gives it back with the viewer still there; the viewer
    leaving gives it back. Takes the mouse from the person at the target for a few seconds."""
    if connected_clients():
        pytest.skip("a client is connected to the agent")
    status = agent("status")
    if status_value(status, "mouse") != "on" or "pointer on" not in status:
        pytest.skip("the mouse switch or the pointer arrow is off, or the agent predates them")

    def held_within(want, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if status_value(agent("status"), "mouse_held") == want:
                return True
            time.sleep(0.2)
        return False

    refused_before = status_value(status, "mouse_attach_failures")
    tool = Client(target, [0])
    viewer = None
    try:
        time.sleep(1.5)
        assert status_value(agent("status"), "mouse_held") == "0", "a test tool alone made the agent take the mouse"
        viewer = Client(target, [0, -239])
        assert held_within("1", 3), "a viewer that gets the arrow: the mouse was not taken within 3 s"
        st = agent("status")
        assert status_value(st, "mouse_attach_failures") == refused_before, f"an attach was refused:\n{st}"
        if status_value(st, "mouse_devices") == "0":
            import warnings
            warnings.warn("no mouse is plugged in to the target: the hold had nothing to hold")
        assert agent("mouse off", root=True).strip() == "mouse off"
        assert held_within("0", 2), "mouse off: still held"
        assert agent("mouse on", root=True).strip() == "mouse on"
        assert held_within("1", 3), "mouse on again with the viewer there: not taken"
        viewer.s.close()
        viewer = None
        assert held_within("0", 7), "the viewer left: the mouse was not given back"
    finally:
        agent("mouse on", root=True)  # as the test found it (it runs only when the switch was on)
        if viewer:
            viewer.s.close()
        tool.s.close()


def test_demo_panel_start_and_stop(target):
    panel = [SH, str(TOOLS / "demo_panel.sh")]
    if connected_clients():
        pytest.skip("a client is connected to the agent: someone may be looking at the screen")
    rc, out = run(panel + ["status"])
    if "demo panel running" in out:
        pytest.skip("a demo panel is running: someone may be using it")
    try:
        rc, out = run(panel + ["start", "60"], timeout=60)
        assert rc == 0 and "demo panel started" in out, out
        rc, out = run(panel + ["status"])
        assert "demo panel running" in out, out
    finally:
        rc, out = run(panel + ["stop"], timeout=60)
    assert rc == 0 and "demo panel stopped" in out, out


PANELS_WITHOUT_X = {   # demo_panel builds for aarch64le from before ON-AG-002 (golden/agent_build.json)
    "02b51069d163c06305f39199522a61c2e64d3977300096db0098a11462d71ba2",
    "f2ded66d37dfbe89347e6d62e6b73c848afe55fe6bca7a9029983ba508fb211c"}


@pytest.mark.watched
def test_demo_panel_close_x(target):
    """ON-AG-002: the X at the top right of the panel's title bar closes it, as in a windowed GUI. A press there lights
    the red button; sliding off puts it out and a release there leaves the panel open; a click closes it. Moves
    and clicks the target's pointer."""
    panel = [SH, str(TOOLS / "demo_panel.sh")]
    if connected_clients():
        pytest.skip("a client is connected to the agent: someone may be looking at the screen")
    rc, out = run(panel + ["status"])
    if "demo panel running" in out:
        pytest.skip("a demo panel is running: someone may be using it")
    sys.path.insert(0, str(TOOLS))
    from hand import Hand
    white = (255, 255, 255)   # B, G, R as the client keeps them
    # Since the 2026-12-08 panels (b79755b) the close button is a red rounded square that is always shown, lighter while
    # pressed (top 0xff6b60 -> 0xff8a80): its pixel (w - 55, 35), above the X's strokes, is checked against itself
    rc, out = pi_ssh("(sha256sum demo_panel 2>/dev/null || openssl dgst -sha256 -r demo_panel) | cut -d' ' -f1")
    assert rc == 0, out
    if out.strip() in PANELS_WITHOUT_X:
        pytest.skip(f"the panel on the target is a build from before the close X ({out.strip()[:8]})")
    tool = None
    try:
        rc, out = run(panel + ["start", "120"], timeout=60)
        assert rc == 0 and "demo panel started" in out, out
        tool = Client(target, [0])   # a test tool: no arrow drawn into its frames, and the target's mouse not taken

        def frame():
            tool.request(0)
            assert tool.update(10), "no frame"

        def running():
            return "demo panel running" in run(panel + ["status"])[1]

        frame()
        bx, by = tool.w - 55, 55     # the middle of the X, where its two strokes cross
        box = (tool.w - 55, 35)      # in the button, above the strokes
        unlit = tool.pixel(*box)
        assert tool.pixel(bx, by) == white and unlit[2] > 200 and unlit[1] < 130 and unlit[0] < 130,             f"no close X: {tool.pixel(bx, by)} at the X, {unlit} in its button"
        lit = lambda px: px[1] >= unlit[1] + 15 and px[0] >= unlit[0] + 15   # lighter: more green and blue
        hand = Hand(tool.s.sendall, tool.w, tool.h, f"{target['host']}:{target['vnc_port']}")

        # 1. pressed: the box turns red; slid off: no longer red; released there: the panel stays
        hand.move(bx, by)
        hand.buttons = 1
        hand._pointer(bx, by)
        time.sleep(0.5)
        frame()
        assert lit(tool.pixel(*box)), f"pressed: the close button is not lighter ({tool.pixel(*box)}, {unlit} unpressed)"
        hand.move(tool.w - 400, 300)
        time.sleep(0.5)
        frame()
        assert tool.pixel(*box) == unlit, "slid off with the button held: the close button is still lit"
        hand.buttons = 0
        hand._pointer(*hand.pos)
        time.sleep(1)
        assert running(), "a press on the X released outside it closed the panel"
        frame()
        assert tool.pixel(*box) == unlit, "released outside: the close button is lit"

        # 2. a click on the X: the panel closes
        hand.click(bx, by)
        end = time.time() + 5
        while running() and time.time() < end:
            time.sleep(0.5)
        assert not running(), "a click on the X did not close the panel within 5 s"
        assert "closed from the panel" in pi_ssh("cat demo.log")[1]
    finally:
        if tool:
            tool.s.close()
        run(panel + ["stop"], timeout=60)


LAUNCH = "/data/opticnerve/bin/launch_panel"
DVFS_SH = "/data/opticnerve/dvfs/bin/dvfsmgr.sh"
SBPANEL = "/data/opticnerve/sbpanel/sbpanel.sh"   # the Power Panel 2 tile's app (parked 2026-12-09)
MOREPOWER = "/data/opticnerve/morepower/morepower.sh"   # the More Power tile's app since 2026-12-08
LAUNCH_TILES = ["Developer Desktop", "Terminal", "Readme", "Gears", "Maze",   # row 1, QNX Apps
                "Demo Panel", "Demo Panel 2", "Power Panel", "Power Panel 2", "More Power"]  # row 2, OpticNerve Apps


def launch_tiles_expected():
    """LAUNCH_TILES, without a panel's tile where the target does not have that panel (or has no sudo, or for a power
    panel no DVFS manager)."""
    mgr = "test -x /data/opticnerve/dvfs/bin/dvfsmgr-rpi5 && "
    needs = {"Demo Panel": "test -x /data/home/qnxuser/demo_panel", "Demo Panel 2": "test -x /data/opticnerve/dpanel/dpanel.sh",
             "Power Panel": mgr + "test -x /data/opticnerve/dvfs/bin/power_panel", "Power Panel 2": mgr + f"test -x {SBPANEL}",
             "More Power": mgr + f"test -x {MOREPOWER}"}
    shown = {t: pi_ssh(f"{c} && test -x /usr/bin/sudo")[0] == 0 for t, c in needs.items()}
    return [t for t in LAUNCH_TILES if shown.get(t, True)]


def launch_panel_installed():
    rc, out = pi_ssh(f"test -x {LAUNCH} && echo yes")
    return "yes" in out


def test_launch_panel_reads_the_configuration(target):
    """ON-AG-003, LP02 (the panel's configuration reader): the launcher panel's tiles from a configuration (`launch_panel -list`, no screen): the image's own,
    then a prepared one with the cases its reader must handle. Changes nothing on the screen."""
    if not launch_panel_installed():
        pytest.skip("no launcher panel on the target (install the agent with opticnerve_deploy.py install)")
    rc, out = pi_ssh(f"{LAUNCH} -list")
    assert rc == 0, out
    names = [l.split("|")[0].split(" ", 2)[2] for l in out.splitlines() if "|" in l]
    assert names == launch_tiles_expected(), out
    # every tile has an icon, and it is on the target (the demo panel's: installed with the panel)
    icons = [l.rsplit("|", 1)[1] for l in out.splitlines() if "|" in l]
    assert all(icons), out
    rc, got = pi_ssh(" && ".join(f"test -r {shlex.quote(i)}" for i in icons) + " && echo ok")
    assert "ok" in got, f"an icon is not on the target: {icons}\n{got}"
    work = f"ontest-lp-{uuid.uuid4().hex[:12]}"
    long_line = "Comment=" + "x" * 503 + "Exec=/bin/evil"   # 511 bytes, then a key that must not be read
    files = {
        "desktop.conf": "# a comment\nLogoText=x\n[Launcher]\nDesktopFileName=b.desktop\nRow=2\nOrder=1\n"
                        "[Launcher]\n DesktopFileName = a.desktop \r\nRow=1\nOrder=2\n"
                        "[Launcher]\nDesktopFileName=a2.desktop\nRow=1\nOrder=1\n"
                        "[Launcher]\nDesktopFileName=a3.desktop\nRow=1\nOrder=1\n"
                        "[Launcher]\nDesktopFileName=long.desktop\n[Launcher]\nDesktopFileName=missing.desktop\n"
                        "[Launcher]\nDesktopFileName=../x.desktop\n[Launcher]\nDesktopFileName=noexec.desktop\n"
                        "[Other]\nDesktopFileName=b.desktop\n",
        "a.desktop": f"[Desktop Entry]\nName=Alpha\nName[de]=Alfa\nExec=/bin/alpha %U\n{long_line}\nIcon=/i/a.png\n"
                     "[Desktop Action x]\nExec=/bin/wrong\n",
        "a2.desktop": "[Desktop Entry]\nName=Beta\nExec=echo 50%%\n",
        "a3.desktop": "[Desktop Entry]\nName=Gamma\nExec=/bin/gamma\n",
        "b.desktop": "[Desktop Entry]\nName=Delta\nExec=GDK_BACKEND=qnx /bin/delta\n",
        "long.desktop": "[Desktop Entry]\nName=Long\nExec=/bin/" + "y" * 300 + "\n",
        "noexec.desktop": "[Desktop Entry]\nName=NoExec\n",
    }
    make = " && ".join(f"printf '%s' '{c}' > {work}/{n}" for n, c in files.items())
    rc, out = pi_ssh(f"mkdir {work} && {make}")
    assert rc == 0, out
    try:
        rc, out = pi_ssh(f"{LAUNCH} -list -noextra -conf {work}")
        assert rc == 0, out
        assert [l for l in out.splitlines() if "|" in l] == [
            "1 1 Beta|echo 50%|", "1 1 Gamma|/bin/gamma|", "1 2 Alpha|/bin/alpha|/i/a.png",
            "2 1 Delta|GDK_BACKEND=qnx /bin/delta|"], out
        for why in ("long.desktop: Exec over 255 bytes", "missing.desktop", "../x.desktop is not a file name",
                    "noexec.desktop: no Name or no Exec", "a line of 511 bytes or more"):
            assert why in out, f"{why!r} not reported:\n{out}"
    finally:
        rc, out = pi_ssh(f"rm -r {work} && ! test -e {work}")
        assert rc == 0, f"could not remove {work} on the target: {out}"


def hand_on(target, c):
    """A hand (host/tools/hand.py) that sends on the client c: the one way tests send input."""
    sys.path.insert(0, str(TOOLS))
    from hand import Hand
    return Hand(c.s.sendall, c.w, c.h, f"{target['host']}:{target['vnc_port']}")


def press_in_turn(h, steps):
    """Sends (keysym, down, wait after) steps with the hand h; whatever it pressed and did not release is released,
    also when a step fails or the run is interrupted."""
    down = []
    try:
        for sym, d, wait in steps:
            h.key(sym, d)
            if d:
                down.append(sym)
            elif sym in down:
                down.remove(sym)
            time.sleep(wait)
    finally:
        for sym in reversed(down):
            h.key(sym, False)


def apps_running(*names):
    """The pids of the target's processes whose name (as pidin shows it, e.g. usr/bin/st) is one of names."""
    rows = (l.split() for l in pi_ssh("rs pidin -f an")[1].splitlines())
    return [r[0] for r in rows if len(r) >= 2 and r[1] in names]


def close_selected_app(target, looks_like, frames):
    """Alt+Tab+Del from a test tool, aimed: hold Alt, press Tab one at a time and, with Tab still down, take a frame
    (frames/tabN.png); the window switcher shows the selected window in the middle of its strip; press Del only when
    that thumbnail looks_like(mean_rgb) the app, else go on, at most 6 Tabs. Returns (Del sent, the means seen)."""
    from PIL import Image
    alt, tab, dele = 0xffe9, 0xff09, 0xffff
    c = Client(target, [0])
    h = hand_on(target, c)

    def key(sym, down):
        h.key(sym, bool(down))
        time.sleep(0.15)
    sent, seen, tab_down = False, [], False
    frames.mkdir(parents=True, exist_ok=True)
    try:
        key(alt, 1)
        for n in range(1, 7):
            key(tab, 1)
            tab_down = True
            time.sleep(0.6)
            path = frames / f"tab{n}.png"
            rc, out = run([sys.executable, str(TOOLS / "vnc_snapshot.py"), "-", "-", str(path)], timeout=60)
            assert rc == 0, out
            box = Image.open(path).convert("RGB").crop((800, 475, 1110, 605)).resize((32, 16))
            px = [box.getpixel((x, y)) for y in range(box.height) for x in range(box.width)]
            rgb = tuple(round(sum(p[k] for p in px) / len(px)) for k in range(3))
            seen.append(rgb)
            if looks_like(rgb):
                key(dele, 1)
                key(dele, 0)
                time.sleep(0.6)
                sent = True
            key(tab, 0)
            tab_down = False
            if sent:
                break
    finally:
        try:
            if tab_down:
                key(tab, 0)
            key(alt, 0)
        finally:
            time.sleep(1.5)
            c.s.close()
    return sent, seen


PANEL_TITLE = (0x62, 0x3d, 0x0a)   # B, G, R of the panels' title bar at (1500, 30): clear of both titles, the mark
                                   # at the launcher's left and the close box at the right; as the client keeps them
POWER_BACKGROUND = (0x1a, 0x14, 0x10)   # B, G, R of the power panel's background at (30, 150); the same title bar
DEMO_COUNT_BOX = (0x20, 0x17, 0x0f)   # B, G, R of the demo panel's count box at (165, 285); the same title bar


VNC_LINE = (0x8e, 0xcf, 0x3e)   # B, G, R of the launcher's "OpticNerve VNC Server" lines (green: the agent answers)


def test_launch_panel_names_the_vnc_server(target):
    """ON-AG-003, LP18 (David, 2026-12-08): the launcher panel's title bar says, in green, that the OpticNerve VNC
    server serves the screen: its name and version, and its port and viewers, from the agent's /dev/opticnerve, two
    lines right of the title. Read through the agent; skips when the launcher panel is not in front."""
    if not launch_panel_installed():
        pytest.skip("no launcher panel on the target")
    if front_panel(target) != "launcher":
        pytest.skip("the launcher panel is not in front")
    c = Client(target, [0])
    c.request(0)
    assert c.update(10), "no frame"
    rows = {y: sum(c.pixel(x, y) == VNC_LINE for x in range(1300, 1780)) for y in range(30, 105)}
    c.s.close()
    first, second = sum(rows[y] for y in range(38, 68)), sum(rows[y] for y in range(72, 102))
    assert first > 20 and second > 20, f"no green server lines in the title bar ({first} and {second} pixels)"


def front_panel(target):
    """Which of our panels is in front: "launcher", "demo", "power" or None (all have the same title bar)."""
    c = Client(target, [0])
    c.request(0)
    assert c.update(10), "no frame"
    title, box, back = c.pixel(1500, 30), c.pixel(165, 285), c.pixel(30, 150)
    c.s.close()
    if title != PANEL_TITLE:
        return None
    if back == POWER_BACKGROUND:
        return "power"
    return "demo" if box == DEMO_COUNT_BOX else "launcher"


def launch_panel_in_front(target):
    return front_panel(target) == "launcher"


def launch_tile_centres():
    """Where the launcher panel's tiles are, from its log ("tile NAME at X,Y size WxH"), the last start's only: the log is
    appended to, and each start's tiles end with "N tiles; panel up" (tiles of an earlier start, such as the ones parked
    on 2026-12-09, are not on the screen)."""
    where, up = {}, False
    for l in pi_ssh("rs cat /data/opticnerve/var/launch.log")[1].splitlines():
        if l.endswith(" tiles; panel up"):
            up = True
        elif l.startswith("tile ") and " at " in l:
            if up:
                where, up = {}, False
            name, rest = l[5:].rsplit(" at ", 1)
            xy, size = rest.split(" size ")
            (x, y), (w, h) = map(int, xy.split(",")), map(int, size.split("x"))
            where[name] = (x + w // 2, y + h // 2)
    return where


def launch_panel_skips(target):
    """The reasons a watched launcher panel test does not run now, as pytest.skip does."""
    if connected_clients():
        pytest.skip("a client is connected to the agent: someone may be looking at the screen")
    if not launch_panel_installed():
        pytest.skip("no launcher panel on the target (install the agent with opticnerve_deploy.py install)")
    for script, name in (("demo_panel.sh", "demo panel"), ("launch_panel.sh", "launcher panel")):
        if f"{name} running" in run([SH, str(TOOLS / script), "status"])[1]:
            pytest.skip(f"a {name} is running: someone may be using it")
    if apps_running("usr/bin/st", "usr/bin/gles3-gears"):
        pytest.skip("a Terminal or Gears is open on the target")
    probe = Client(target, [0])
    probe.s.close()
    if (probe.w, probe.h) != (1920, 1080):
        pytest.skip(f"the switcher and close X positions are those of 1920x1080, not {probe.w}x{probe.h}")


def tool_click(target, xy):
    tool = Client(target, [0])
    hand_on(target, tool).click(*xy)
    time.sleep(0.3)   # the release is injected before the connection goes
    tool.s.close()


@pytest.mark.watched
def test_launch_panel(target, tmp_path):
    """ON-AG-003, LP03 (each tile opens its app as often as needed), LP06 (running apps listed, never blocking), LP07
    (stop and the close X), LP12 (the demo panel tile), LP15 (the power panel tile): the launcher panel, driven by a
    test tool as an OculiX test drives it. A click on the Terminal tile opens a Terminal, Alt+Tab+Del (aimed at it) closes it and the panel is in
    front again, and the next click opens it again; the same for Gears; while an app runs the panel lists it, and when
    it has closed no more; the demo panel tile opens our demo panel as qnxuser, its close X ends it, and `stop -apps`
    ends one started from the tile; the power panel tile opens the power panel as qnxuser and its close X ends it; a
    click on a tile whose app runs starts a second one; `stop` leaves a started app
    running and `stop -apps` ends it; the close X ends the panel. Moves and clicks the target's pointer and types
    (1920x1080 only). Where the power panel tile is shown and the DVFS manager does not run, LP15 starts the manager
    (as root, in Auto: the clock may go up to 2400 MHz) and stops it again right after, checking the clock is back at
    1500 MHz. Skips when a power panel already runs; LP15 alone is left out, with a warning, when the manager's state
    is not clear, or while its start at boot is pending (opticnerve_deploy.py boot on -dvfs)."""
    launch_panel_skips(target)
    mgr_up = False   # LP15: a DVFS manager that runs and answers is used, and left running
    # whether or not the tile is shown: someone may be using a power panel, and the test's stop -apps and its cleanup's
    # slay would end it (X-05); checked before the manager's status, which a run that skips need not wait for (X-02)
    out = pi_ssh("rs pidin -f an")[1]
    assert "procnto" in out, f"pidin did not list the target's processes: {out[-200:]}"
    if "power_panel" in out or "sbengine" in out:   # ours, or the sbpanel tile's engine
        pytest.skip("a power panel is already running on the target")
    power_tile = "Power Panel" in launch_tiles_expected()
    lp15_out = power_tile and dvfs_boot_pending() or None   # why LP15 is left out
    if power_tile and not lp15_out:
        st = pi_ssh(f"rs sh {DVFS_SH} status; test -e /dev/dvfs_ext && echo dvfs_ext")[1].splitlines()
        guard = any(l.startswith("dvfsmgr.sh: guardian") for l in st)
        stale = any("has not moved" in l for l in st)
        if "dvfsmgr.sh: running" in st and "dvfs_ext" in st and not stale:
            mgr_up = True
        elif not ("dvfsmgr.sh: not running" in st and "dvfs_ext" not in st and not guard):
            lp15_out = f"the DVFS manager's state is not clear: {st}"
    if lp15_out:
        import warnings
        warnings.warn(f"LP15 (the power panel tile) left out: {lp15_out}")
    qnxuser = pi_ssh("id -u qnxuser")[1].strip()
    panel = [SH, str(TOOLS / "launch_panel.sh")]
    apps = {"Terminal": ("usr/bin/st", lambda rgb: max(rgb) < 25),                                 # a black window
            # mostly blue: blue the largest channel; the turning red gear can cover much of the thumbnail (blue 140 in
            # the run of 2026-12-10), the launcher's (43, 50, 64) and the grey switcher's (102, 104, 98) are not
            "Gears": ("usr/bin/gles3-gears", lambda rgb: rgb[2] > 110 and rgb[2] > max(rgb[:2]) + 50)}

    def click(xy):
        tool_click(target, xy)

    def panel_in_front():
        return launch_panel_in_front(target)

    def power_panels():
        """The effective uids of the power panels running (the tile's panel, dvfs/bin/power_panel), from root's list
        of every process."""
        rc, out = pi_ssh("rs pidin -f anW")   # W: the effective uid, last on each line
        assert rc == 0 and "procnto" in out, f"pidin did not list the target's processes: {out[-200:]}"
        return [l.split()[-1] for l in out.splitlines() if "dvfs/bin/power_panel" in l]

    try:
        rc, out = run(panel + ["start"], timeout=60)
        assert rc == 0 and "launcher panel started" in out, out
        where = launch_tile_centres()
        assert set(launch_tiles_expected()) <= set(where), where
        assert panel_in_front(), "the launcher panel is not on the screen"
        for name, (proc, looks_like) in apps.items():
            for n in (1, 2):   # opens it as often as needed
                click(where[name])
                end = time.time() + 10
                while not apps_running(proc) and time.time() < end:
                    time.sleep(0.5)
                assert apps_running(proc), f"{name}, click {n}: the app did not start within 10 s"
                time.sleep(2)
                status = run(panel + ["status"])[1]
                assert f"started by it: {name}" in status, status
                sent, seen = close_selected_app(target, looks_like, tmp_path / f"{name}-{n}")
                assert sent, f"{name}, click {n}: never selected in the window switcher (middle means {seen})"
                end = time.time() + 10
                while apps_running(proc) and time.time() < end:
                    time.sleep(0.5)
                assert not apps_running(proc), f"{name}, click {n}: still running after Alt+Tab+Del"
                assert panel_in_front(), f"{name}, click {n}: the panel is not in front after the app closed"
                time.sleep(1)   # the panel looks at its apps every 0.5 s
                status = run(panel + ["status"])[1]
                assert f"started by it: {name}" not in status, f"{name}, click {n}: still listed\n{status}"
                time.sleep(3)   # past the panel's guard against a second start within 3 s

        # LP12: the demo panel tile starts our demo panel as qnxuser (demo_panel.sh status runs as qnxuser, whose
        # pidin does not list root's processes); the panel lists it while it runs; its close X ends it and the
        # launcher panel is in front again; and one started from the tile is ended by `stop -apps`
        if "Demo Panel" in where:
            # the OpticNerve mark loaded at the panel's last start, twice: the tile's icon and the title bar's mark
            log = pi_ssh("rs cat /data/opticnerve/var/launch.log")[1].splitlines()
            mark = [l for l in log if l.startswith("image /data/opticnerve/share/opticnerve_mark.png")]
            assert len(mark) >= 2 and all("shown at" in l for l in mark[-2:]), f"the mark did not load: {mark[-2:]}"
            demo = [SH, str(TOOLS / "demo_panel.sh"), "status"]
            for n, how in ((1, "close X"), (2, "stop -apps")):
                click(where["Demo Panel"])
                end = time.time() + 10
                while "demo panel running" not in run(demo)[1] and time.time() < end:
                    time.sleep(0.5)
                assert "demo panel running" in run(demo)[1], f"demo panel {n}: did not start as qnxuser within 10 s"
                time.sleep(2)
                print(pi_ssh("rs pidin -f an | grep -E 'demo_panel|sudo'")[1])   # for the record: what runs
                assert front_panel(target) == "demo", f"demo panel {n}: not in front"
                assert "started by it: Demo Panel" in run(panel + ["status"])[1]
                if how == "close X":
                    click((1920 - 55, 55))   # the demo panel's X: it is in front (checked above)
                    time.sleep(2)
                    assert "no demo panel" in run(demo)[1], "the demo panel's close X did not end it"
                    assert panel_in_front(), "the launcher panel is not in front after the demo panel closed"
                    time.sleep(1)   # the panel looks at its apps every 0.5 s
                    assert "started by it: Demo Panel" not in run(panel + ["status"])[1]
                    time.sleep(3)   # past the panel's guard against a second start within 3 s
                else:
                    rc, out = run(panel + ["stop", "-apps"], timeout=60)
                    assert "ended Demo Panel" in out and "still runs" not in out, out
                    time.sleep(1)
                    assert "no demo panel" in run(demo)[1], f"stop -apps did not end the demo panel\n{out}"
                    rc, out = run(panel + ["start"], timeout=60)
                    assert rc == 0 and "launcher panel started" in out, out
                    time.sleep(2)

        # LP15 (the power panel tile): the tile starts the power panel (dvfs/bin/power_panel, since the tiles parked on
        # 2026-12-09) as qnxuser, with the DVFS manager running (started here when it is not, and stopped again right
        # after); the launcher lists it while it runs; its close X ends it and the launcher panel is in front again
        if "Power Panel" in where and not lp15_out:
            log = pi_ssh("rs cat /data/opticnerve/var/launch.log")[1].splitlines()
            icon = [l for l in log if l.startswith("image /data/opticnerve/share/power_panel_icon.png")]
            assert icon and "shown at" in icon[-1], f"the power panel's icon did not load: {icon[-1:]}"
            started_mgr = False

            def mgr_lines():
                return [l for l in pi_ssh("rs tail -40 /data/opticnerve/var/launch.log")[1].splitlines()
                        if l.startswith("power panels: ") or l == "Power Panel: no DVFS manager running: ignored"]
            try:
                if not mgr_up:
                    # LP15 (greyed out, David 2026-12-11): with no manager the tile is greyed out and a click on it
                    # starts nothing; the launcher says so in its log
                    assert mgr_lines()[-1:] == ["power panels: no DVFS manager running"], mgr_lines()
                    click(where["Power Panel"])
                    time.sleep(3)
                    assert not power_panels(), "a click on the greyed-out power panel tile started a panel"
                    assert mgr_lines()[-1:] == ["Power Panel: no DVFS manager running: ignored"], mgr_lines()
                    # counted as ours before the start: its guardian may bring the manager up after start gave up
                    started_mgr = True
                    rc, out = pi_ssh(f"rs sh {DVFS_SH} start")
                    if "already running" in out:
                        started_mgr = False
                    assert rc == 0 and "dvfsmgr.sh: started" in out, out
                # the tile usable within a few seconds of the manager's first samples (the launcher looks every 0.5 s)
                end = time.time() + 10
                while mgr_lines()[-1:] != ["power panels: the DVFS manager runs"] and time.time() < end:
                    time.sleep(0.5)
                assert mgr_lines()[-1:] == ["power panels: the DVFS manager runs"], mgr_lines()
                click(where["Power Panel"])
                end = time.time() + 10
                while not power_panels() and time.time() < end:
                    time.sleep(0.5)
                assert power_panels() == [qnxuser], "the power panel did not start as qnxuser within 10 s"
                time.sleep(2)
                assert front_panel(target) == "power", "the power panel is not in front"
                assert "started by it: Power Panel (group" in run(panel + ["status"])[1]
                click((1920 - 55, 55))   # the power panel's X
                end = time.time() + 10   # its end may wait on the manager
                while power_panels() and time.time() < end:
                    time.sleep(0.5)
                assert not power_panels(), "the power panel's close X did not end it within 10 s"
                # the launcher's record of its end: status 0, the panel's own exit (a kill is -15); the panel's own
                # output does not reach the launcher's log
                ended = [l for l in pi_ssh("rs tail -20 /data/opticnerve/var/launch.log")[1].splitlines()
                         if l.startswith("Power Panel: pid ") and " ended " in l]
                assert ended and ended[-1].endswith("ended (status 0)"), f"the power panel did not exit by itself: {ended[-1:]}"
                assert panel_in_front(), "the launcher panel is not in front after the power panel closed"
                time.sleep(1)   # the panel looks at its apps every 0.5 s
                assert "started by it: Power Panel (group" not in run(panel + ["status"])[1]
                time.sleep(3)   # past the panel's guard against a second start within 3 s
            finally:
                if started_mgr:   # stopped here, so the clock is not left in Auto for the rest of the test
                    try:
                        # the tile's panel, as qnxuser's, if its close X failed
                        rc, stop = pi_ssh(f"slay -f power_panel >/dev/null 2>&1; "
                                          f"rs sh {DVFS_SH} stop", timeout=180)
                    except subprocess.TimeoutExpired:
                        rc, stop = None, "no answer within 180 s"
                    # read whether or not the stop answered, and reported with it either way (U-04); each read has
                    # a short limit of its own, so that a firmware that does not answer cannot hide the stop's
                    # report (Y-05)
                    def read(cmd):
                        try:
                            return pi_ssh(cmd, timeout=30)[1]   # status may take about 23 s on a slow tick
                        except subprocess.TimeoutExpired:
                            return "no answer within 30 s"
                    hz = read("vcmailbox 0x00030002 8 8 3 0").split()
                    st = read(f"rs sh {DVFS_SH} status").strip()
                    seen = f"stop: {stop.strip()}\nclock: {hz}\nstatus: {st}"
                    assert rc == 0 and "stopped;" in stop, f"dvfsmgr.sh stop did not confirm 1500 MHz\n{seen}"
                    assert len(hz) >= 7 and hz[5] == "0x00000003" and int(hz[6], 16) == 1500000000, \
                        f"the clock was not left at 1500 MHz\n{seen}"

        # a running tile never blocks: Gears, then (past the guard, with Alt+Tab back to the panel) Gears again
        click(where["Gears"])
        time.sleep(4)
        assert len(apps_running("usr/bin/gles3-gears")) == 1, "Gears did not start"
        c = Client(target, [0])   # Alt+Tab once: the window behind Gears, the panel, comes to the front
        try:
            press_in_turn(hand_on(target, c), ((0xffe9, True, 0.2), (0xff09, True, 0.2), (0xff09, False, 0.2),
                                               (0xffe9, False, 1.5)))
        finally:
            c.s.close()
        assert panel_in_front(), "Alt+Tab from Gears did not bring the panel to the front"
        click(where["Gears"])
        time.sleep(4)
        assert len(apps_running("usr/bin/gles3-gears")) == 2, "a click on a running tile did not start a second app"
        assert run(panel + ["status"])[1].count("started by it: Gears") == 2

        # stop leaves the apps running; stop -apps ends them
        rc, out = run(panel + ["stop"], timeout=60)
        assert rc == 0 and "launcher panel stopped" in out, out
        assert len(apps_running("usr/bin/gles3-gears")) == 2, "stopping the panel ended the apps it started"
        rc, out = run(panel + ["stop", "-apps"], timeout=60)
        assert out.count("ended Gears") == 2 and "still runs" not in out, out
        assert not apps_running("usr/bin/gles3-gears"), out

        # the close X ends the panel
        rc, out = run(panel + ["start"], timeout=60)
        assert rc == 0, out
        click((1920 - 55, 55))
        time.sleep(2)
        assert "no launcher panel" in run(panel + ["status"])[1]
        assert "closed from the panel" in pi_ssh("rs tail -3 /data/opticnerve/var/launch.log")[1]
    finally:
        run(panel + ["stop", "-apps"], timeout=60)
        run([SH, str(TOOLS / "demo_panel.sh"), "stop"], timeout=60)   # one from the tile, if stop -apps missed it
        # one from the tile, if stop -apps missed it; unconditional, as the test skips when one ran before it (X-01)
        pi_ssh("slay -f power_panel >/dev/null 2>&1")


def chord_close_selected_app(target, looks_like, frames):
    """The key chord as a viewer sends it, aimed (ON-AG-004): hold Q 0.4 s, hold N (its auto-repeat, sent by hand as
    a second N down after 0.5 s, opens the switcher), take a frame, and if the middle thumbnail looks_like(mean_rgb)
    the app press X; else let N go and press it again (one step each), at most 6. Q up ends the chord. Returns (X
    sent, the means seen)."""
    from PIL import Image
    c = Client(target, [0])
    h = hand_on(target, c)
    strip = (300, 475, 1620, 605)   # the switcher's strip of thumbnails, at 1920x1080

    def key(ch, down):
        h.key(ord(ch), bool(down))
        time.sleep(0.15)

    def frame(path):
        rc, out = run([sys.executable, str(TOOLS / "vnc_snapshot.py"), "-", "-", str(path)], timeout=60)
        assert rc == 0, out
        return Image.open(path).convert("RGB")

    def mean(img, box):
        small = img.crop(box).resize((32, 16))
        px = [small.getpixel((x, y)) for y in range(small.height) for x in range(small.width)]
        return tuple(round(sum(p[k] for p in px) / len(px)) for k in range(3))
    sent, seen, n_down, q_down = False, [], False, False
    frames.mkdir(parents=True, exist_ok=True)
    before = mean(frame(frames / "before.png"), strip)
    try:
        key("q", 1)
        q_down = True
        time.sleep(0.4)
        for n in range(1, 7):
            key("n", 1)
            n_down = True
            if n == 1:
                time.sleep(0.5)
                key("n", 1)   # the repeat of a held key: the chord begins with N still down
            time.sleep(0.6)
            img = frame(frames / f"n{n}.png")
            rgb, open_ = mean(img, (800, 475, 1110, 605)), mean(img, strip) != before
            seen.append((rgb, "switcher" if open_ else "no switcher"))
            if open_ and looks_like(rgb):
                key("x", 1)
                key("x", 0)
                time.sleep(0.6)
                sent = True
            key("n", 0)
            n_down = False
            if sent:
                break
    finally:
        try:
            if n_down:
                key("n", 0)
            if q_down:
                key("q", 0)
        finally:
            time.sleep(1.5)
            c.s.close()
    return sent, seen


def type_text(target, text, rollover):
    """Types text and Return through the agent, as a person: with rollover, each key goes down 40 ms before the key
    before it goes up (then the hand's gap to the next); without, each key goes down and up in turn."""
    c = Client(target, [0])
    h = hand_on(target, c)
    try:
        if not rollover:
            h.keys([ord(ch) for ch in text] + [0xff0d])
        else:
            prev = None
            for sym in [ord(ch) for ch in text] + [0xff0d]:
                if prev == sym:
                    h.key(prev, False)
                    prev = None
                h.key(sym, True)
                time.sleep(0.04)
                if prev is not None:
                    h.key(prev, False)
                prev = sym
            h.key(prev, False)
        time.sleep(0.5)
    finally:
        c.s.close()


@pytest.mark.watched
def test_key_chord(target, tmp_path):
    """ON-AG-004, KC01 (typing is unchanged with the chord on) and KC02 (the chord switches and closes apps): with the
    launcher panel up and a Terminal opened from it (logged in as the login user), a command with q, n and x typed
    with rollover and without reaches the Terminal as typed; Q held with N tapped brings the panel to the front and
    again the Terminal (Alt+Tab); Q held, N held and X (aimed at the Terminal with the switcher's frame) closes it
    and the panel is in front. Moves and clicks the target's pointer and types (1920x1080 only)."""
    launch_panel_skips(target)
    status = agent("status")
    if status_value(status, "chord") != "on":
        pytest.skip(f"the agent's key chord is not on (chord {status_value(status, 'chord')!r})")
    chords = int(status_value(status, "chords"))
    panel = [SH, str(TOOLS / "launch_panel.sh")]
    out_file = "/data/home/qnxuser/on_chord.txt"

    def chord_tap():
        """Q held 0.4 s, N tapped, Q let go: one Alt+Tab. The connection's slot shows no chord state after it."""
        c = Client(target, [0])
        try:
            press_in_turn(hand_on(target, c), ((ord("q"), True, 0.4), (ord("n"), True, 0.1), (ord("n"), False, 0.6),
                                               (ord("q"), False, 1.5)))
            slots = [l for l in agent("status").splitlines() if l.startswith("slot ")]
            assert slots and not any(" chord_" in l for l in slots), f"a slot still in a chord: {slots}"
        finally:
            c.s.close()

    try:
        pi_ssh(f"rs rm -f {out_file}")
        rc, out = run(panel + ["start"], timeout=60)
        assert rc == 0 and "launcher panel started" in out, out
        where = launch_tile_centres()
        assert "Terminal" in where, where
        tool_click(target, where["Terminal"])
        end = time.time() + 10
        while not apps_running("usr/bin/st") and time.time() < end:
            time.sleep(0.5)
        assert apps_running("usr/bin/st"), "the Terminal did not start within 10 s"
        time.sleep(2)

        # the image's Terminal starts at a login prompt: log in as the login user (the user name has q, n and x)
        c = Client(target, [0])
        try:
            h = hand_on(target, c)
            h.keys([ord(ch) for ch in os.environ["ON_LOGIN_USER"]] + [0xff0d])
            time.sleep(1)
            h.keys([ord(ch) for ch in os.environ["ON_LOGIN_PASSWORD"]] + [0xff0d])
            time.sleep(2)
        finally:
            c.s.close()

        # KC01: typing, with and without rollover
        type_text(target, f"echo qnxuser qnx >> {out_file}", rollover=True)
        type_text(target, f"echo qnx quiet next >> {out_file}", rollover=False)
        # Q held back, then N 0.2 s later with Q let go first (a roll after the hold), and N 0.05 s later (too soon)
        c = Client(target, [0])
        try:
            h = hand_on(target, c)
            h.keys([ord(ch) for ch in "echo "])
            time.sleep(0.3)
            q, n = ord("q"), ord("n")
            press_in_turn(h, ((q, True, 0.2), (n, True, 0.04), (q, False, 0.04), (n, False, 0.3)))
            h.key(ord("x"))
            time.sleep(0.3)
            press_in_turn(h, ((q, True, 0.05), (n, True, 0.04), (n, False, 0.04), (q, False, 0.3)))
            h.keys([ord(ch) for ch in f" >> {out_file}"] + [0xff0d])
            time.sleep(0.5)
        finally:
            c.s.close()
        time.sleep(1)
        rc, got = pi_ssh(f"cat {out_file}")
        assert rc == 0 and got.splitlines() == ["qnxuser qnx", "qnx quiet next", "qnxqn"], \
            f"typed text arrived as {got!r}"

        # KC02: Q+N switches: the panel comes to the front, then the Terminal again
        chord_tap()
        assert launch_panel_in_front(target), "Q held with N tapped did not bring the panel to the front"
        chord_tap()
        assert not launch_panel_in_front(target), "Q held with N tapped did not bring the Terminal back"

        # KC02: Q+N+X closes the app selected
        sent, seen = chord_close_selected_app(target, lambda rgb: max(rgb) < 25, tmp_path / "close")
        assert sent, f"the Terminal was never selected in the window switcher (middle means {seen})"
        end = time.time() + 10
        while apps_running("usr/bin/st") and time.time() < end:
            time.sleep(0.5)
        assert not apps_running("usr/bin/st"), "the Terminal still runs after Q+N+X"
        assert launch_panel_in_front(target), "the panel is not in front after the Terminal closed"
        status = agent("status")
        assert int(status_value(status, "chords")) == chords + 3, status
    finally:
        run(panel + ["stop", "-apps"], timeout=60)
        pi_ssh(f"rs rm -f {out_file}")
