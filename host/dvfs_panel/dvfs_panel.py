#!/usr/bin/env python3
"""The Pi 5 power panel for the host: shows and sets the ARM clock through dvfsmgr-rpi5 on the target.

    python dvfs_panel.py                 connect to the Pi (ON_SSH_HOST, default 10.30.1.116) over SSH by key
    python dvfs_panel.py --sim           a simulated Pi, nothing to connect to
    python dvfs_panel.py --snapshot F    save a PNG of the window after a few seconds and exit (render checks)

It runs `dvfs_hold -serve` on the target over one SSH session and holds that session open. A level set from the
panel is held by that session: closing the panel, or losing the connection, returns the manager to Auto.
Needs Python 3.8+ with tkinter (Windows: in the python.org installer; Ubuntu: apt install python3-tk; macOS: the
python.org installer, or Homebrew's python-tk). The snapshot also needs Pillow, and on macOS the terminal needs the
Screen Recording permission for it. On macOS an SSH host alias works as --host (for example --host QnxPi5).
"""
import argparse
import os
import queue
import random
import subprocess
import sys
import threading
import time
import tkinter as tk

REMOTE = "/data/opticnerve/dvfs/bin/dvfs_hold -serve"
HISTORY = 120  # samples kept for the graph, one a second
# Right after a command changes the level the manager's rate is unknown until its next sample reads it: rate_hz -1 for
# up to a second, the other values still the last sample's (dvfs/qnx/dvfsmgr.c). Shown as it comes, the clock went to
# "?" and the graph got a gap. The last rate reported stays instead, as in the More Power panel (David, 2026-12-08:
# from the old value to the new one, no gap); a rate still unknown RATE_HOLD after the last one reported shows as
# unknown. Two sample intervals and a half: one is the manager's own design, the second allows a late sample.
RATE_HOLD = 2.5
MAC = sys.platform == "darwin"

BG, PANEL, FG, DIM, ACCENT, WARN, BAD, GOOD = (
    "#10141a", "#1b222c", "#e8edf3", "#8a96a6", "#3fa9f5", "#f5a623", "#e5484d", "#3ecf8e")
FAN = "#b48cff"   # the fan's line on the graph
SERIES_LEGEND = (("clock", ACCENT), ("temperature", WARN), ("voltage", GOOD), ("fan", FAN))
TITLE, TITLE_EDGE, TITLE_FG ="#0a3d62", "#2a8ad6", "#7fe0a0"   # the title bar of the panels on the Pi


def parse_ext(text):
    """The key-value lines of /dev/dvfs_ext into a dict of strings."""
    d = {}
    for line in text.splitlines():
        k, _, v = line.partition(" ")
        if k:
            d[k] = v.strip()
    return d


class SshBackend:
    """dvfs_hold -serve on the target over one SSH session."""

    def __init__(self, host, user, port):
        args = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=5",
                "-p", str(port)]
        if os.name == "nt":
            # Windows' own ssh: name the MAC we use with the target
            args += ["-m", "hmac-sha2-256-etm@openssh.com"]
        if MAC:
            # macOS resolves a .local name (the target's qnxpi.local, as an SSH alias) to an IPv6 address first, a
            # global or a link-local one, so the title bar showed that instead of the IPv4 address the Pi's own panel
            # shows (measured 2026-12-10): over IPv4, as the target is reached on the LAN
            args += ["-4"]
        # the shell prints its pid and becomes dvfs_hold, so that pid is the one the manager reports as controller_pid
        # while this panel holds a level; SSH_CONNECTION's third field is the target's address, for the title bar
        args += [f"{user}@{host}", f"echo pid $$ $SSH_CONNECTION; exec {REMOTE}"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, bufsize=1, creationflags=flags)
        first = self._line().split()
        self.pid = first[1] if len(first) > 1 and first[0] == "pid" else None
        # user@address as the Pi's own panel shows it (an SSH alias given as --host shows as the address it reached)
        self.name = f"{user}@{first[4] if len(first) >= 6 else host}"

    def _line(self):
        line = self.p.stdout.readline()
        if not line:
            err = self.p.stderr.read().strip().splitlines()
            raise ConnectionError(err[-1] if err else "connection closed")
        return line.rstrip("\n")

    def status(self):
        self.p.stdin.write("status\n")
        self.p.stdin.flush()
        lines = []
        while True:
            line = self._line()
            if line == ".":
                return parse_ext("\n".join(lines))
            lines.append(line)

    def command(self, cmd):
        self.p.stdin.write(cmd + "\n")
        self.p.stdin.flush()
        return self._line()

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=3)
        except Exception:
            self.p.kill()


class SimBackend:
    """A simulated Pi 5 and manager with the same commands and keys, for running the panel without a target."""

    def __init__(self):
        self.levels = [2400, 2200, 2000, 1800, 1500]  # the boot start's levels on the Pi (opticnerve_deploy.py DVFS_LEVELS)
        self.low = len(self.levels) - 1
        self.mode, self.semi, self.level, self.temp, self.seq = "auto", self.low, self.low, 48.0, 0
        self.min = -1
        self.load = [5, 3, 2, 4]
        self.name = "simulated Pi 5"
        self.pid = "1"

    def status(self):
        time.sleep(0.05)
        self.seq += 1
        t = self.seq
        busy = (t // 20) % 2 == 1  # twenty seconds busy, twenty idle
        self.load = [min(100, max(0, (92 if busy else 6) + random.randint(-5, 5))) for _ in range(4)]
        off = self.temp >= 70
        hi = self.low if off else 0
        if self.mode == "auto":
            want = 0 if max(self.load) > 80 else self.low
            if self.min >= 0:
                want = min(want, self.min)
        else:
            want = self.semi
        self.level = max(want, hi)
        mhz = self.levels[self.level]
        target = 42 + (mhz - 1500) / 900 * 6 + max(self.load) * 0.22 * mhz / 2400
        self.temp += (target - self.temp) * 0.08
        volt = 750000 + (mhz - 1500) * 134
        fan = 0 if self.temp < 50 else 77 if self.temp < 60 else 128 if self.temp < 67.5 else 179
        return {
            "version": "sim", "manager_pid": "0", "sample": str(t), "firmware": "ok", "mode": self.mode,
            "controller_pid": "1" if self.mode == "semi" else "0", "level": str(self.level),
            "levels": ",".join(map(str, self.levels)), "allowed_from": str(hi),
            "lowest_only": "temperature" if off else "none", "cap_off_mc": "70000", "cap_on_mc": "65000",
            "temp_mc": str(int(self.temp * 1000)), "throttled": "0x0", "fan": str(fan),
            "rate_hz": str(mhz * 1000000), "measured_hz": str(mhz * 1000000 + random.randint(-30000, 30000)),
            "volt_uv": str(volt), "load": ",".join(map(str, self.load)), "clients": "1:-1",
        }

    def command(self, cmd):
        parts = cmd.split()
        if parts[0] == "auto":
            self.mode = "auto"
        elif parts[0] == "level" and 0 <= int(parts[1]) < len(self.levels):
            self.mode, self.semi = "semi", int(parts[1])
        elif parts[0] == "min":
            self.min = int(parts[1])
        elif parts[0] == "unmin":
            self.min = -1
        else:
            return "err Invalid argument"
        return "ok"

    def close(self):
        pass


class Worker(threading.Thread):
    """Talks to the backend off the UI thread: a status every second, and the panel's commands in between."""

    def __init__(self, make_backend):
        super().__init__(daemon=True)
        self.make_backend = make_backend
        self.cmds = queue.Queue()
        self.out = queue.Queue()
        self.stop = threading.Event()

    def run(self):
        backend = None
        while not self.stop.is_set():
            try:
                if backend is None:
                    self.out.put(("conn", "connecting"))
                    backend = self.make_backend()
                    self.out.put(("conn", backend.name))
                    self.out.put(("pid", backend.pid))
                t0 = time.monotonic()
                while not self.cmds.empty():
                    cmd = self.cmds.get_nowait()
                    self.out.put(("reply", cmd, backend.command(cmd)))
                self.out.put(("status", backend.status()))
                self.stop.wait(max(0.0, 1.0 - (time.monotonic() - t0)))
            except Exception as e:  # lost connection: report, wait, try again
                self.out.put(("error", str(e)))
                if backend:
                    backend.close()
                backend = None
                self.stop.wait(3)
        if backend:
            backend.close()


class Panel:
    def __init__(self, root, worker, title):
        self.root, self.worker = root, worker
        self.hist = []  # (mhz, temp_c, volt_v, fan_pct)
        self.good_rate = {}  # key -> (the last value above 0, when it came)
        self.levels = []
        root.title(title)
        root.configure(bg=BG)
        root.minsize(760, 560)
        self.pid = None  # the target's pid of this panel's dvfs_hold
        if os.name == "nt":
            face, sizes = "Segoe UI", (26, 10, 12)
        elif MAC:  # Aqua Tk's points are smaller on screen than Windows' and Linux's
            face, sizes = "Helvetica Neue", (30, 12, 14)
        else:
            face, sizes = "DejaVu Sans", (24, 9, 11)
        self.big = (face, sizes[0], "bold")
        self.small = (face, sizes[1])
        self.mid = (face, sizes[2], "bold")

        # the title bar of the Pi's own panel (dvfs/qnx/power_panel.c): the title at the left; at the right the
        # manager, then user@address (or the connection's state)
        head = tk.Frame(root, bg=TITLE)
        head.pack(fill="x")
        tk.Frame(root, bg=TITLE_EDGE, height=2).pack(fill="x", pady=(0, 10))
        tk.Label(head, text="Raspberry Pi 5 Power", font=self.big, fg="#ffffff", bg=TITLE).pack(
            side="left", padx=16, pady=10)
        right = tk.Frame(head, bg=TITLE)
        right.pack(side="right", padx=16)
        tk.Label(right, text="DVFS Manager dvfsmgr-rpi5", font=self.mid, fg=TITLE_FG, bg=TITLE).pack(anchor="e")
        self.conn = tk.Label(right, text="", font=self.mid, fg=TITLE_FG, bg=TITLE)
        self.conn.pack(anchor="e")

        tiles = tk.Frame(root, bg=BG)
        tiles.pack(fill="x", padx=12)
        self.tile = {}
        for i, (key, label) in enumerate([("clock", "ARM clock"), ("mode", "Mode"), ("thr", "Throttle"),
                                          ("temp", "Temperature"), ("volt", "Core voltage"), ("fan", "Fan")]):
            f = tk.Frame(tiles, bg=PANEL, padx=12, pady=8)
            f.grid(row=i // 3, column=i % 3, sticky="nsew", padx=4, pady=4)
            tiles.columnconfigure(i % 3, weight=1, uniform="tile")  # three equal columns, whatever the values
            tk.Label(f, text=label.upper(), font=self.small, fg=DIM, bg=PANEL).pack(anchor="w")
            v = tk.Label(f, text="–", font=self.big, fg=FG, bg=PANEL)
            v.pack(anchor="w")
            sub = tk.Label(f, text="", font=self.small, fg=DIM, bg=PANEL)
            sub.pack(anchor="w")
            self.tile[key] = (v, sub)

        self.loads = tk.Canvas(root, height=34, bg=BG, highlightthickness=0)
        self.loads.pack(fill="x", padx=16, pady=(6, 0))
        self.graph = tk.Canvas(root, height=150, bg=PANEL, highlightthickness=0)
        self.graph.pack(fill="both", expand=True, padx=16, pady=8)

        self.btns = tk.Frame(root, bg=BG)
        self.btns.pack(fill="x", padx=12, pady=(0, 6))
        self.msg = tk.Label(root, text="", font=self.small, fg=DIM, bg=BG, anchor="w")
        self.msg.pack(fill="x", padx=16, pady=(0, 12))
        self.buttons = {}
        self.status = {}
        root.after(100, self.poll)

    def build_buttons(self, levels):
        for w in self.btns.winfo_children():
            w.destroy()
        self.buttons = {}
        specs = [("auto", "Auto")] + [(f"level {i}", f"{m} MHz") for i, m in enumerate(levels)]
        for i, (cmd, text) in enumerate(specs):
            if MAC:
                # Aqua draws tk.Button natively and ignores its colours, so the highlighted button would not show:
                # a label that takes the click instead
                b = tk.Label(self.btns, text=text, font=self.mid, padx=10, pady=10, bg=PANEL, fg=FG,
                             cursor="pointinghand")
                b.bind("<ButtonRelease-1>", lambda e, c=cmd: self.send(c))
            else:
                b = tk.Button(self.btns, text=text, font=self.mid, relief="flat", bd=0, padx=10, pady=10,
                              bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground=BG,
                              command=lambda c=cmd: self.send(c))
            b.grid(row=0, column=i, sticky="ew", padx=4)
            self.btns.columnconfigure(i, weight=1)
            self.buttons[cmd] = b

    def send(self, cmd):
        self.msg.config(text=f"sent: {cmd}", fg=DIM)
        self.worker.cmds.put(cmd)

    def poll(self):
        try:
            while True:
                item = self.worker.out.get_nowait()
                if item[0] == "status":
                    self.show(item[1])
                elif item[0] == "pid":
                    self.pid = item[1]
                elif item[0] == "conn":
                    self.conn.config(text=item[1], fg=TITLE_FG)
                elif item[0] == "reply":
                    ok = item[2] == "ok"
                    self.msg.config(text=f"{item[1]}: {item[2]}", fg=GOOD if ok else BAD)
                elif item[0] == "error":
                    self.conn.config(text=f"not connected: {item[1]}", fg=BAD)
                    self.good_rate = {}  # no manager: hold no rate over the gap
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def hold_rate(self, s, now):
        """RATE_HOLD: a rate of -1 (unknown) shows the last one above 0 for up to RATE_HOLD seconds after it came."""
        for k in ("rate_hz", "measured_hz"):
            try:
                v = int(s.get(k, ""), 0)
            except ValueError:
                v = -1
            g = self.good_rate.get(k)
            if v > 0:
                self.good_rate[k] = (s[k], now)
            elif s.get("mode") and g and now - g[1] <= RATE_HOLD:
                s[k] = g[0]

    def show(self, s):
        self.hold_rate(s, time.monotonic())
        self.status = s
        def num(k, d=-1):
            try:
                return int(s.get(k, ""), 0)
            except ValueError:
                return d

        levels = [int(x) for x in s.get("levels", "").split(",") if x.strip().isdigit()]
        if levels != self.levels:
            self.levels = levels
            self.build_buttons(levels)
        rate, meas, volt, temp, fan = (num("rate_hz"), num("measured_hz"), num("volt_uv"), num("temp_mc"),
                                       num("fan"))
        level, allowed = num("level"), num("allowed_from", 0)
        mode = s.get("mode", "?")
        # the clock, voltage, temperature and fan in their graph lines' colours; the temperature red from cap_on (the
        # manager's lower threshold), since orange is its colour below it
        self.set_tile("clock", f"{rate // 1000000} MHz" if rate >= 0 else "?",
                      f"measured {meas / 1e6:.0f} MHz" if meas >= 0 else "", ACCENT)
        self.set_tile("volt", f"{volt / 1e6:.3f} V" if volt >= 0 else "?", "read only", GOOD)
        tcol = BAD if temp >= num("cap_on_mc", 65000) else WARN
        self.set_tile("temp", f"{temp / 1000:.1f} °C" if temp >= 0 else "?",
                      f"levels off at {num('cap_off_mc', 70000) // 1000} °C", tcol)
        self.set_tile("fan", f"{fan * 100 // 255} %" if fan >= 0 else "?", f"{fan} of 255" if fan >= 0 else "",
                      FAN)
        held = mode == "semi"
        self.set_tile("mode", "Fixed" if held else "Auto",
                      f"level {level}" + ((" (this panel)" if s.get("controller_pid") == self.pid else
                                           " (other client)") if held else ""))
        thr = s.get("throttled", "?")
        self.set_tile("thr", "OK" if thr == "0x0" else thr, f"firmware {s.get('firmware', '?')}",
                      GOOD if thr == "0x0" else BAD)
        reasons = s.get("lowest_only", "none")
        if reasons != "none":
            self.msg.config(text="lowest level only: " + reasons.replace("_", " "), fg=WARN)

        for cmd, b in self.buttons.items():
            on = (cmd == "auto" and not held) or (held and cmd == f"level {level}")
            off = cmd.startswith("level") and int(cmd.split()[1]) < allowed
            b.config(bg=ACCENT if on else PANEL, fg=BG if on else (DIM if off else FG))

        self.draw_loads([int(x) for x in s.get("load", "-1").split(",") if x.strip().lstrip("-").isdigit()])
        self.hist.append((rate / 1e6 if rate >= 0 else None, temp / 1000 if temp >= 0 else None,
                          volt / 1e6 if volt >= 0 else None, fan * 100 / 255 if fan >= 0 else None))
        self.hist = self.hist[-HISTORY:]
        self.draw_graph()

    def set_tile(self, key, value, sub, color=FG):
        v, s = self.tile[key]
        v.config(text=value, fg=color)
        s.config(text=sub)

    def draw_loads(self, loads):
        c = self.loads
        c.delete("all")
        w = max(c.winfo_width(), 200)
        if not loads or loads[0] < 0:
            c.create_text(0, 17, text="CPU load: not measured", anchor="w", fill=DIM, font=self.small)
            return
        bw = (w - 10 * (len(loads) - 1)) / len(loads)
        for i, ld in enumerate(loads):
            x = i * (bw + 10)
            c.create_rectangle(x, 8, x + bw, 30, fill=PANEL, width=0)
            c.create_rectangle(x, 8, x + bw * ld / 100, 30, fill=ACCENT if ld < 80 else WARN, width=0)
            c.create_text(x + 6, 19, text=f"CPU{i} {ld}%", anchor="w", fill=FG, font=self.small)

    def draw_graph(self):
        c = self.graph
        c.delete("all")
        w, h = max(c.winfo_width(), 200), max(c.winfo_height(), 100)
        pad = 24
        for frac, ends in ((0, ("2400 MHz", "80 °C", "1.00 V", "100 %")), (0.5, ()),
                           (1, ("1500 MHz", "30 °C", "0.70 V", "0 %"))):
            y = pad + (h - 2 * pad) * frac
            c.create_line(pad, y, w - pad, y, fill="#2a3340")
            x = pad + 4  # the four series' ends, each in its line's colour, " / " between them in grey
            for i, end in enumerate(ends):
                for text, col in (((" / ", DIM),) if i else ()) + ((end, SERIES_LEGEND[i][1]),):
                    x = c.bbox(c.create_text(x, y - 8, text=text, anchor="w", fill=col, font=self.small))[2]
        x = w - pad  # the legend, right to left
        for name, col in reversed(SERIES_LEGEND):
            x = c.bbox(c.create_text(x, 12, text=name, anchor="e", fill=col, font=self.small))[0] - 10
        n = len(self.hist)
        if n < 2:
            return

        def xy(i, v, lo, hi):
            x = pad + (w - 2 * pad) * (HISTORY - n + i) / (HISTORY - 1)
            return x, pad + (h - 2 * pad) * (1 - (min(max(v, lo), hi) - lo) / (hi - lo))

        # the clock, temperature, voltage and fan, each on its own scale (the labels give the ends)
        for idx, lo, hi, col in ((0, 1500, 2400, ACCENT), (1, 30, 80, WARN), (2, 0.70, 1.00, GOOD), (3, 0, 100, FAN)):
            pts = []
            for i, sample in enumerate(self.hist):
                if sample[idx] is not None:
                    pts.extend(xy(i, sample[idx], lo, hi))
            if len(pts) >= 4:
                c.create_line(*pts, fill=col, width=2)


def snapshot(root, path):
    from PIL import ImageGrab  # only for --snapshot
    root.attributes("-topmost", True)  # the grab is of the screen: nothing may cover the window
    root.update()
    time.sleep(0.3)
    root.update()
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(path)
    print(f"saved {path} ({w}x{h})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sim", action="store_true", help="a simulated Pi 5, nothing to connect to")
    ap.add_argument("--host", default=os.environ.get("ON_SSH_HOST", "10.30.1.116"))
    ap.add_argument("--user", default=os.environ.get("ON_LOGIN_USER", "qnxuser"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("ON_SSH_PORT", "22")))
    ap.add_argument("--snapshot", metavar="PNG", help="save the window after --after seconds and exit")
    ap.add_argument("--after", type=float, default=6.0)
    a = ap.parse_args()

    if os.name == "nt":
        try:  # sharp text on scaled displays
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    make = SimBackend if a.sim else (lambda: SshBackend(a.host, a.user, a.port))
    worker = Worker(make)
    root = tk.Tk()
    Panel(root, worker, "Raspberry Pi 5 Power" + (" (simulated)" if a.sim else ""))
    if MAC:
        # Cmd-Q closes the window like its close button, so the finally below ends the SSH session (and the hold);
        # and a window started from a terminal comes to the front
        root.createcommand("tk::mac::Quit", root.destroy)
        root.lift()
        root.attributes("-topmost", True)
        root.after(500, lambda: root.attributes("-topmost", False))
    worker.start()
    failed = []
    if a.snapshot:
        def snap():  # the window closes also when the grab fails (Wayland: X11 cannot grab the screen, tester 2026-12-13)
            try:
                snapshot(root, a.snapshot)
            except Exception as e:
                print(f"snapshot failed: {e}", file=sys.stderr)
                failed.append(e)
            finally:
                root.destroy()
        root.after(int(a.after * 1000), snap)
    try:
        root.mainloop()
    finally:
        worker.stop.set()
        worker.join(timeout=4)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
