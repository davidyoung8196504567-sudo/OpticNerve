// The OpticNerve launcher test: OculiX opens each tile of our launcher panel (agent/demo/launch_panel.c) on a QNX 8.0
// target through the OpticNerve agent, as a person in a viewer does, and closes the app again with the agent's key
// chord (hold Q, then N, then X: Alt+Tab+Del with Tab held, which closes the window selected in the window switcher).
// Each step prints PASS, FAIL or N/A; the exit status is the number of failures.
//
//   java -cp "tigervnc-java-oculix-2.0.4.jar;oculixapi-4.0.0-windows.jar" host/demo/LauncherTest.java HOST|- PASSWORD|- [OUTDIR] [-gl] [-only=NAME,...] [-hand]
//   java -cp oculixide-5.0.0-complete-win.jar host/demo/LauncherTest.java HOST|- PASSWORD|- [OUTDIR] [-gl] [-only=NAME,...] [-hand]
//   (the first: OculiX 4.0.0, configuration ON-VNC-1; the second, what we run since 2026-12-08: the jar of an OculiX
//   5.0.0 development build alone, which carries the TigerVNC client inside)
// A - for HOST or PASSWORD takes ON_HOST or ON_VNC_PASSWORD from the environment or the settings file
// (host/tools/opticnerve.env.example); SSH goes to ON_SSH_HOST:ON_SSH_PORT (default HOST, port 22).
//
// Needs the agent running on HOST (port ON_VNC_PORT, key chord on), the launcher panel in front with no app of it
// running (host/tools/launch_panel.sh start), and ON_LOGIN_PASSWORD (SSH reads the panel's log and state, the core
// dumps, and closes what a failed step leaves open). Configuration ON-VNC-1: the tigervnc-java-oculix jar first.
//
// The tests (IDs in private/docs/DESIGN_LAUNCHER.md):
//   SU01 (connect to the agent), SU02 (the launcher panel in front with its tiles), SU03 (no app of the panel running)
//   LP13 (a tile opens its app, the key chord closes it): Terminal, Readme, Demo Panel, Power Panel, the tiles
//        that need no OpenGL
//   LP14 (an OpenGL tile opens its app, the key chord closes it): Developer Desktop, Gears, Maze; only with -gl, and
//        N/A on a target without a GPU (/dev/dri/card0, which the QEMU guest's virtual display does not have)
//   LP16 (the Power Panel 2 tile: used as a person would, closed by its X): Auto shown, 2400 MHz holds the clock
//        (the manager's /dev/dvfs_ext over SSH, and the screen), Auto releases it, a hold left when the X closes it
//        ends; nothing of it left running
//   LP17 (the Demo Panel 2 tile: the same): +1 three times, Lamp, typing, Reset, by OCR; closed by its X
//   LP19 (the More Power tile: the same): opens as the tech car, M on the shifter holds a level, + steps it up,
//        the Auto lane releases it; the car button gives the muscle car, slot 1 of its H gate holds a level, A
//        releases it; a hold left when the X closes it ends; nothing of it left running
//   The tiles run in the launcher's order, left to right and top to bottom: More Power, as the muscle car, last
//        LP16, LP17 and LP19 are N/A where their tiles are not shown
//   TD01 (the panel left as it was found: in front, nothing of it running, no new core dump)
// For each tile: a click on it starts the app (the panel's state lists it, and the panel is no longer in front); the
// chord, aimed at the app's thumbnail in the switcher, closes it (gone from the state); the panel is in front again
// (after an app closes the window manager may raise the image's own launcher: Q+N then brings ours back); no new core
// dump. -only= runs only the tiles named. The pointer jumps straight to each tile, unless -hand or ON_HAND=1.
// Captures go to OUTDIR (default demo-out/launcher): each app as opened, and each step of the switcher.
import java.awt.image.BufferedImage;
import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import javax.imageio.ImageIO;
import org.sikuli.vnc.VNCScreen;

public class LauncherTest {
    // A setting (docs/SETTINGS.md): the environment first, then the settings file ON_CONFIG (default
    // ~/.config/opticnerve/env), then the default given. The file's grammar is host/tools/on_env.sh's: a line
    // [export] NAME=VALUE [# comment], VALUE 'text', "text" or text without spaces, # or quotes, taken literally.
    static String cfg(String name, String dflt) {
        String v = System.getenv(name);
        if (v != null && !v.isEmpty()) return v;
        String f = System.getenv("ON_CONFIG");
        java.nio.file.Path p = java.nio.file.Paths.get(f != null && !f.isEmpty() ? f
                : System.getProperty("user.home") + "/.config/opticnerve/env");
        java.util.regex.Pattern line = java.util.regex.Pattern.compile("^\\s*(?:export\\s+)?" + name
                + "=(?:'([^']*)'|\"([^\"]*)\"|([^\\s#'\"]*))\\s*(?:#.*)?$");
        try {
            for (String l : java.nio.file.Files.readAllLines(p)) {
                java.util.regex.Matcher m = line.matcher(l);
                if (!m.matches()) continue;
                String x = m.group(1) != null ? m.group(1) : m.group(2) != null ? m.group(2) : m.group(3);
                if (!x.isEmpty()) return x;
            }
        } catch (java.io.IOException e) { /* no settings file, or not readable: the default */ }
        return dflt;
    }

    // HOST and PASSWORD on the command line, or "-" for the settings ON_HOST and ON_VNC_PASSWORD; the port is ON_VNC_PORT.
    static String target(String arg) { return arg.equals("-") ? cfg("ON_HOST", "10.30.1.116") : arg; }
    static String vncPassword(String arg) {
        if (!arg.equals("-")) return arg;
        String pw = cfg("ON_VNC_PASSWORD", null);
        if (pw == null) throw new IllegalStateException("set ON_VNC_PASSWORD (in the environment or the settings file)");
        return pw;
    }
    static int vncPort() { return Integer.parseInt(cfg("ON_VNC_PORT", "5901")); }
    static VNCScreen s;
    static File out;
    static int fails, checks, nas;
    static String host;

    static final String[] PLAIN = {"Terminal", "Readme", "Demo Panel", "Power Panel"};
    static final String[] GL = {"Developer Desktop", "Gears", "Maze"};
    static final String[] ORDER = {"Developer Desktop", "Terminal", "Readme", "Gears", "Maze",
            "Demo Panel", "Demo Panel 2", "Power Panel", "Power Panel 2", "More Power"};

    static void check(String test, String name, boolean ok, String detail) {
        checks++;
        if (!ok) fails++;
        System.out.printf("%-4s %s %s: %s%n", ok ? "PASS" : "FAIL", test, name, detail);
    }

    static void na(String test, String name, String why) {
        nas++;
        System.out.printf("N/A  %s %s: %s%n", test, name, why);
    }

    static void caption(String text) {
        System.out.println();
        System.out.println("==> " + text);
    }

    // One SSH session (a shell on the target, as the login user) for the whole test. rs runs a command as root
    // through sudo, as in host/tools/pi_ssh.sh; the password goes into the session, never to the output.
    static Process ssh;
    static java.io.BufferedReader sshOut;
    static java.io.Writer sshIn;

    static String sh(String commands) throws Exception {
        if (ssh == null) {
            String askpass = new File("host/tools/pi_askpass.sh").getAbsolutePath().replace('\\', '/');
            String user = cfg("ON_LOGIN_USER", "qnxuser");
            String sshHost = cfg("ON_SSH_HOST", host), sshPort = cfg("ON_SSH_PORT", "22");
            ProcessBuilder pb = new ProcessBuilder("bash", "-c", "exec ssh $@", "ssh", "-q", "-o", "PubkeyAuthentication=no",
                    "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new", "-p", sshPort, user + "@" + sshHost, "sh -s")
                    .redirectErrorStream(true);
            pb.environment().put("SSH_ASKPASS", askpass);
            pb.environment().put("SSH_ASKPASS_REQUIRE", "force");
            pb.environment().put("DISPLAY", "x");
            pb.environment().put("ON_LOGIN_PASSWORD", cfg("ON_LOGIN_PASSWORD", "")); // for pi_askpass.sh
            ssh = pb.start();
            sshOut = new java.io.BufferedReader(new java.io.InputStreamReader(ssh.getInputStream()));
            sshIn = new java.io.OutputStreamWriter(ssh.getOutputStream());
            String pw = cfg("ON_LOGIN_PASSWORD", "").replace("'", "'\\''");
            sshIn.write("rs() { echo '" + pw + "' | sudo -S -p '' \"$@\"; }\n");
        }
        sshIn.write(commands + " 2>&1; echo '#end'\n");
        sshIn.flush();
        StringBuilder said = new StringBuilder();
        for (String l; (l = sshOut.readLine()) != null && !l.equals("#end"); ) said.append(l).append('\n');
        return said.toString();
    }

    // The panel's tiles and where they are, from its log ("tile NAME at X,Y size WxH"), the last start's only: the log
    // is appended to, and each start's tiles end with "N tiles; panel up" (tiles of an earlier start, such as the
    // ones parked on 2026-12-09, are not on the screen).
    static Map<String, int[]> tiles() throws Exception {
        Map<String, int[]> where = new LinkedHashMap<>();
        java.util.regex.Pattern p = java.util.regex.Pattern.compile("^tile (.+) at (\\d+),(\\d+) size (\\d+)x(\\d+)$");
        boolean up = false;
        for (String l : sh("rs grep -e '^tile ' -e ' tiles; panel up$' /data/opticnerve/var/launch.log").split("\n")) {
            if (l.trim().endsWith(" tiles; panel up")) { up = true; continue; }
            java.util.regex.Matcher m = p.matcher(l.trim());
            if (m.matches() && up) { where.clear(); up = false; }
            if (m.matches())
                where.put(m.group(1), new int[] {Integer.parseInt(m.group(2)), Integer.parseInt(m.group(3)),
                        Integer.parseInt(m.group(4)), Integer.parseInt(m.group(5))});
        }
        return where;
    }

    // The apps the panel started that still run (its state file: "GROUP NAME" a line), by name with their groups.
    static Map<String, List<String>> running() throws Exception {
        Map<String, List<String>> r = new LinkedHashMap<>();
        for (String l : sh("cat /dev/shmem/opticnerve-launch.state").split("\n")) {
            String[] g = l.trim().split(" ", 2);
            if (g.length == 2 && g[0].matches("\\d+")) r.computeIfAbsent(g[1], k -> new ArrayList<>()).add(g[0]);
        }
        return r;
    }

    static List<String> dumps() throws Exception {
        List<String> d = new ArrayList<>(Arrays.asList(sh("rs ls /data/var/dumper").trim().split("\n")));
        d.removeIf(String::isEmpty);
        return d;
    }

    static BufferedImage frame() throws Exception {
        return s.capture().getImage();
    }

    static void save(BufferedImage img, String name) throws Exception {
        ImageIO.write(img, "png", new File(out, name + ".png"));
    }

    // Our panels' title bar at (1500, 30), the demo panel's count box at (165, 285), and the launcher's background at
    // (30, 150): the launcher panel has the title bar and its background, and not the count box (agent/demo/
    // launch_panel.c, demo_panel.c). Power Panel (dvfs/qnx/power_panel.c) has the same title bar; its background
    // there is 0x10141a.
    static final int TITLE_BAR = 0x0a3d62, COUNT_BOX = 0x0f1720, LAUNCHER_BG = 0x1c2430;

    static boolean launcherInFront(BufferedImage img) {
        return img.getWidth() == 1920 && img.getHeight() == 1080 && (img.getRGB(1500, 30) & 0xffffff) == TITLE_BAR
                && (img.getRGB(165, 285) & 0xffffff) != COUNT_BOX && (img.getRGB(30, 150) & 0xffffff) == LAUNCHER_BG;
    }

    // The mean colour of a box of img, from every 4th pixel each way.
    static double[] mean(BufferedImage img, int x0, int y0, int x1, int y1) {
        double[] m = new double[3];
        int n = 0;
        for (int y = y0; y < y1; y += 4)
            for (int x = x0; x < x1; x += 4) {
                int p = img.getRGB(x, y);
                m[0] += (p >> 16) & 0xff;
                m[1] += (p >> 8) & 0xff;
                m[2] += p & 0xff;
                n++;
            }
        for (int k = 0; k < 3; k++) m[k] /= n;
        return m;
    }

    static double dist(double[] a, double[] b) {
        return Math.sqrt((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]) + (a[2] - b[2]) * (a[2] - b[2]));
    }

    static String rgb(double[] m) {
        return String.format("(%.0f,%.0f,%.0f)", m[0], m[1], m[2]);
    }

    // The window switcher at 1920x1080: its strip of thumbnails, and the selected one in the middle of it; THUMB is that
    // thumbnail inside its highlight frame (the whole screen of its window, shrunk to 352x160).
    static final int[] STRIP = {300, 475, 1620, 605}, MIDDLE = {800, 475, 1110, 605}, THUMB = {779, 460, 1131, 620};

    // A box of img as a 32x16 grid of mean colours, from every 2nd pixel each way: small enough that a whole screen and
    // the switcher's thumbnail of it come out alike.
    static double[] grid(BufferedImage img, int x0, int y0, int x1, int y1) {
        double[] g = new double[32 * 16 * 3];
        for (int j = 0; j < 16; j++)
            for (int i = 0; i < 32; i++) {
                double[] m = mean2(img, x0 + (x1 - x0) * i / 32, y0 + (y1 - y0) * j / 16,
                        x0 + (x1 - x0) * (i + 1) / 32, y0 + (y1 - y0) * (j + 1) / 16);
                System.arraycopy(m, 0, g, (j * 32 + i) * 3, 3);
            }
        return g;
    }

    static double[] mean2(BufferedImage img, int x0, int y0, int x1, int y1) {
        double[] m = new double[3];
        int n = 0;
        for (int y = y0; y < y1; y += 2)
            for (int x = x0; x < x1; x += 2) {
                int p = img.getRGB(x, y);
                m[0] += (p >> 16) & 0xff;
                m[1] += (p >> 8) & 0xff;
                m[2] += p & 0xff;
                n++;
            }
        for (int k = 0; k < 3; k++) m[k] /= Math.max(n, 1);
        return m;
    }

    // The mean difference of two grids, per colour channel (0 alike, 255 opposite).
    static double gridDist(double[] a, double[] b) {
        double d = 0;
        for (int k = 0; k < a.length; k++) d += Math.abs(a[k] - b[k]);
        return d / a.length;
    }

    // Q held, N tapped, Q let go: one Alt+Tab, which brings the next window to the front.
    static void chordTap() throws Exception {
        handKey("q", true);
        Thread.sleep(400);
        handKey("n", true);
        Thread.sleep(100);
        handKey("n", false);
        Thread.sleep(600);
        handKey("q", false);
        Thread.sleep(1500);
    }

    // The chord as a viewer sends it, aimed: Q held 0.4 s, N held (its auto-repeat, sent as a second N down after
    // 0.5 s, opens the switcher), then N let go and pressed again for each next window. Each step's frame is saved
    // and the middle thumbnail's mean colour taken. The window that was in front when the chord began (the app) is the
    // one selected on the last step of a round (Alt+Tab's order: each Tab selects the next window, and a full round
    // comes back to the one in front), so with the windows counted beforehand (windows) it is selected first on step
    // windows. X goes out there, on the first round, if the thumbnail is also the one most like the app's own screen
    // (appGrid): nearer than 10, or at most 0.6 of the next nearest (the thumbnails of the 8 tiles' apps against the
    // other windows' on the runs of 2026-11-27: 0.0 to 1.9 against 25 and more; Gears, which moves, 42 against 80;
    // Maze, which moves more, 74 against 68). Otherwise the round is read: when the first step's thumbnail comes round
    // again the switcher has gone through all the windows, and X is pressed when the selection comes round to the
    // app's step again, if the other windows' thumbnails came round unchanged (the app's own may move, as Gears and
    // Maze do). The mean colour of the app's own frame did not aim reliably: Widget Factory's window, small on black,
    // came nearer to the image's launcher (2026-11-27). Returns what happened, for the report; xSent tells whether X
    // went out.
    static boolean xSent;

    static String chordClose(String name, double[] app, double[] appGrid, int windows) throws Exception {
        xSent = false;
        String tag = name.replace(' ', '_');
        double[] before = mean(frame(), STRIP[0], STRIP[1], STRIP[2], STRIP[3]);
        List<double[]> seen = new ArrayList<>();
        List<Double> like = new ArrayList<>();
        StringBuilder log = new StringBuilder();
        int period = 0, pick = -1;
        boolean nDown = false, qDown = false;
        try {
            handKey("q", true);
            qDown = true;
            Thread.sleep(400);
            for (int step = 1; step <= 10; step++) {
                handKey("n", true);
                nDown = true;
                if (step == 1) {
                    Thread.sleep(500);
                    handKey("n", true); // the repeat of a held key: the chord begins with N still down
                }
                Thread.sleep(600);
                BufferedImage img = frame();
                save(img, tag + "_switcher_" + step);
                boolean open = dist(mean(img, STRIP[0], STRIP[1], STRIP[2], STRIP[3]), before) > 2;
                double[] m = mean(img, MIDDLE[0], MIDDLE[1], MIDDLE[2], MIDDLE[3]);
                seen.add(m);
                double d = gridDist(grid(img, THUMB[0], THUMB[1], THUMB[2], THUMB[3]), appGrid);
                like.add(d);
                log.append(String.format(" %d:%s~%.0f%s", step, rgb(m), d, open ? "" : "(no switcher)"));
                if (!open) break;
                // The first round: X on step windows if its thumbnail is clearly the app's
                if (step == windows && windows > 1) {
                    double next = Double.MAX_VALUE;
                    for (int i = 0; i < step - 1; i++) next = Math.min(next, like.get(i));
                    if (d < next && (d < 10 || d < 0.6 * next)) {
                        handKey("x", true);
                        handKey("x", false);
                        Thread.sleep(600);
                        xSent = true;
                        log.append(String.format(" X [first round: %d windows counted, the app's thumbnail %.0f against %.0f]",
                                windows, d, next));
                        handKey("n", false);
                        nDown = false;
                        break;
                    }
                    log.append(" [not clearly the app's: reading the round]");
                }
                if (period == 0 && step > 1 && dist(m, seen.get(0)) < 2) {
                    period = step - 1;
                    pick = period - 1;   // the last step of the round: the window in front when the chord began
                    log.append(String.format(" [%d windows; the app's is step %d, %.0f from the app's colour]",
                            period, period, dist(seen.get(pick), app)));
                    if (period == 1) break;   // only the app: X would close nothing else, but there is no round to read
                }
                // X when the selection is on the app's step again, and the round is still the one read: every other
                // step since matched its window's thumbnail (an app's own thumbnail may move: Gears, Maze)
                boolean inStep = true;
                for (int i = period; i < step - 1 && period > 0; i++)
                    if (i % period != pick && dist(seen.get(i), seen.get(i % period)) >= 2) inStep = false;
                if (period > 0 && pick >= 0 && (step - 1) % period == pick && step > period && inStep) {
                    handKey("x", true);
                    handKey("x", false);
                    Thread.sleep(600);
                    xSent = true;
                    log.append(" X");
                }
                handKey("n", false);
                nDown = false;
                if (xSent) break;
            }
        } finally {
            if (nDown) handKey("n", false);
            if (qDown) handKey("q", false);
            Thread.sleep(1500);
        }
        return log.toString().trim();
    }

    // Brings our launcher panel to the front with Q+N if it is not there (at most 3 times); true if it is.
    static boolean launcherToFront() throws Exception {
        for (int i = 0; i < 3 && !launcherInFront(frame()); i++)
            chordTap();
        return launcherInFront(frame());
    }

    // The process groups of the panel's apps already running at the setup (SU03): someone's, never ended by the test.
    static final Set<String> found = new HashSet<>();
    static boolean foundFront = true;

    // Ends whatever the panel started that still runs (their process groups), as launch_panel.sh stop -apps does;
    // not the apps the setup found running.
    static String endApps() throws Exception {
        StringBuilder ended = new StringBuilder();
        for (Map.Entry<String, List<String>> e : running().entrySet())
            for (String g : e.getValue()) {
                if (found.contains(g)) continue;
                sh("rs sh -c 'kill -s TERM -- -" + g + "'");
                ended.append(ended.length() > 0 ? ", " : "").append(e.getKey());
            }
        if (ended.length() > 0) Thread.sleep(2000);
        return ended.toString();
    }

    // Any error ends the run as a failure: OculiX's VNC threads would otherwise keep the program alive.
    public static void main(String[] a) {
        int errors = 0;
        try {
            run(a);
        } catch (Throwable e) {
            System.out.println("FAIL the test stopped on an error: " + e);
            errors++;
        }
        try {
            teardown();
        } catch (Throwable e) {
            System.out.println("FAIL TD01 (the panel left as it was found): " + e);
            errors++;
        }
        int code = fails + errors;
        try {
            if (ssh != null) ssh.destroy();
            if (s != null) s.stop();
        } catch (Throwable ignored) {
        }
        System.out.println();
        System.out.printf("%d checks, %d failed, %d N/A%n", checks, code, nas);
        System.out.println(code == 0 ? "ALL PASSED" : code + " FAILED");
        System.exit(code);
    }

    static List<String> dumpsBefore;
    static boolean connected;

    static void run(String[] a) throws Exception {
        host = target(a[0]);
        List<String> args = Arrays.asList(a);
        boolean gl = args.contains("-gl");
        glides = args.contains("-hand") || "1".equals(cfg("ON_HAND", ""));
        List<String> only = null;
        for (String x : a) if (x.startsWith("-only=")) only = Arrays.asList(x.substring(6).split(","));
        out = new File(a.length > 2 && !a[2].startsWith("-") ? a[2] : "demo-out/launcher").getAbsoluteFile();
        out.mkdirs();
        Object p = Class.forName("com.tigervnc.rfb.SecurityClient").getField("secTypes").get(null);
        p.getClass().getMethod("setParam", String.class).invoke(p, "VncAuth,None");

        caption("Setup: connecting to the OpticNerve agent, and finding the launcher panel and its tiles");
        s = VNCScreen.start(host, vncPort(), vncPassword(a[1]), 10, 1000);
        connected = s != null && s.capture() != null;
        check("SU01", "(connect to the agent)", connected, host + ":" + vncPort() + (connected ? "" : ", no frame"));
        if (!connected) return;
        dumpsBefore = dumps();
        Map<String, int[]> where = tiles();
        BufferedImage start = frame();
        save(start, "00_launcher");
        boolean front = launcherInFront(start);
        List<String> missing = new ArrayList<>(Arrays.asList(PLAIN));
        missing.addAll(Arrays.asList(GL));
        missing.removeAll(where.keySet());
        check("SU02", "(the launcher panel in front with its tiles)", front && missing.isEmpty(),
                (front ? "in front" : "NOT in front") + ", " + where.size() + " tiles" + (missing.isEmpty() ? "" : ", missing " + missing));
        Map<String, List<String>> was = running();
        for (List<String> g : was.values()) found.addAll(g);
        foundFront = front;
        check("SU03", "(no app of the panel running)", was.isEmpty(), was.isEmpty() ? "none" : "running: " + was.keySet());
        if (!front || !missing.isEmpty() || !was.isEmpty()) {
            System.out.println("     setup failed: the tile tests are skipped");
            return;
        }
        double[] launcher = mean(start, 0, 0, 1920, 1080);

        boolean gpu = !sh("test -e /dev/dri/card0 && echo gpu").trim().isEmpty();
        // The tiles in the launcher's order, left to right and top to bottom (David, 2026-12-08), so More Power is last
        for (String name : ORDER) {
            if (only != null && !only.contains(name)) continue;
            boolean isGl = Arrays.asList(GL).contains(name);
            if (isGl || Arrays.asList(PLAIN).contains(name)) {
                String id = isGl ? "LP14 (an OpenGL tile opens its app, the key chord closes it)"
                                 : "LP13 (a tile opens its app, the key chord closes it)";
                if (isGl && !gl) { na(id, name, "not asked for (-gl)"); continue; }
                if (isGl && !gpu) { na(id, name, "no GPU on this target (no /dev/dri/card0: the virtual display)"); continue; }
                tile(id, name, where.get(name), launcher, isGl);
                continue;
            }
            String id = name.equals(POWER) ? "LP16 (the power panel tile: used as a person would, closed by its X)"
                    : name.equals(DEMO2) ? "LP17 (the second demo panel tile: used as a person would, closed by its X)"
                    : "LP19 (the More Power tile: used as a person would, closed by its X)";
            if (!where.containsKey(name)) { na(id, name, "its tile is not shown (the panel is not installed)"); continue; }
            if (name.equals(POWER)) powerPanel(id, where.get(name));
            else if (name.equals(MORE)) morePower(id, where.get(name));
            else demoPanel2(id, where.get(name));
        }
    }

    // One tile: open, close with the chord, the panel in front again, no new core dump.
    static void tile(String id, String name, int[] t, double[] launcher, boolean isGl) throws Exception {
        String tag = name.replace(' ', '_');
        caption(name + ": clicking its tile");
        List<String> d0 = dumps();
        handClick(t[0] + t[2] / 2 + (int) ((hand.nextDouble() - 0.5) * t[2] / 4),
                  t[1] + t[3] / 2 + (int) ((hand.nextDouble() - 0.5) * t[3] / 4));
        int secs = name.equals("Developer Desktop") ? 30 : 10;
        boolean listed = false, away = false;
        long t0 = System.nanoTime();
        for (long end = t0 + secs * 1_000_000_000L; System.nanoTime() < end && !(listed && away); Thread.sleep(250)) {
            listed = running().containsKey(name);
            away = !launcherInFront(frame());
        }
        double took = (System.nanoTime() - t0) / 1e9;
        Thread.sleep(isGl ? 4000 : 2000);   // the app draws its first frames
        BufferedImage app = frame();
        save(app, tag + "_open");
        check(id, name + ": opens", listed && away, String.format("%s, %s (%.1f s)",
                listed ? "the panel lists it" : "NOT listed by the panel",
                away ? "the panel left the front" : "the panel is STILL in front", took));
        if (!listed) {
            System.out.println("     not started: closing nothing");
            launcherToFront();
            return;
        }

        caption(name + ": closing it with the key chord (hold Q, then N; X on its thumbnail)");
        double[] appMean = mean(app, 0, 0, 1920, 1080);
        // The switcher's windows: our panel, the image's own launcher (the quick-start image keeps it running), and
        // each app the panel started
        int windows = 2 + running().size();
        String how = chordClose(name, appMean, grid(app, 0, 0, 1920, 1080), windows);
        boolean gone = false;
        for (long end = System.nanoTime() + 10_000_000_000L; System.nanoTime() < end && !gone; Thread.sleep(500))
            gone = !running().containsKey(name);
        check(id, name + ": the key chord closes it", xSent && gone,
                (xSent ? "X on its thumbnail" : "X NOT sent") + ", " + (gone ? "gone" : "STILL running")
                        + "; app " + rgb(appMean) + ", launcher " + rgb(launcher) + "; steps" + " " + how);
        if (!gone) System.out.println("     ended over SSH: " + endApps());

        boolean back = launcherToFront();
        if (!back) save(frame(), tag + "_not_back");
        Thread.sleep(3000);   // past the panel's guard against a second start within 3 s
        List<String> d1 = dumps();
        d1.removeAll(d0);
        check(id, name + ": the panel in front again, no new core dump", back && d1.isEmpty(),
                (back ? "in front" : "NOT in front") + ", " + (d1.isEmpty() ? "no new core dump" : "new core dumps " + d1));
    }

    // LP16 (the power panel tile: used as a person would, closed by its X) and LP17 (the second demo panel tile: the
    // same), each when its tile is shown. Their layouts (1920x1080: buttons, OCR regions, fixed pixels) are the ones
    // the session that made the panels measured, 2026-12-08. A step's state is polled every 0.5 s for up to 5 s: the
    // panel shows a change on its next status sample, about 1 s apart.
    static final String POWER = "Power Panel 2", DEMO2 = "Demo Panel 2", MORE = "More Power";
    static final int LIT = 0x3fa9f5;   // the power panel's active button, inside its face (not on its label)

    interface Cond { boolean ok() throws Exception; }

    static boolean until(double secs, Cond c) throws Exception {
        for (long end = System.nanoTime() + (long) (secs * 1e9); System.nanoTime() < end; Thread.sleep(500))
            if (c.ok()) return true;
        return c.ok();
    }

    static int px(int x, int y) throws Exception {
        return frame().getRGB(x, y) & 0xffffff;
    }

    static String ocr(int x, int y, int w, int h) throws Exception {
        return s.newRegion(x, y, w, h).text().replaceAll("\\s+", " ").trim();
    }

    // A key of the DVFS manager's /dev/dvfs_ext, read over SSH: the manager's own word beside the screen's.
    static String ext(String key) throws Exception {
        for (String l : sh("cat /dev/dvfs_ext").split("\n"))
            if (l.startsWith(key + " ")) return l.substring(key.length() + 1).trim();
        return "";
    }

    // The launcher panel in front, and neither new panel (whose title bar is the launcher's colour) on the screen.
    static boolean launcherBack() throws Exception {
        BufferedImage f = frame();
        return launcherInFront(f) && (f.getRGB(80, 600) & 0xffffff) != 0x1b222c && (f.getRGB(60, 580) & 0xffffff) != 0x14283b;
    }

    // Opens a panel from its tile: the launcher lists it and the panel's fixed pixel is on the screen.
    static boolean openTile(String id, String name, int[] t, int fx, int fy, int frgb) throws Exception {
        caption(name + ": clicking its tile");
        handClick(t[0] + t[2] / 2, t[1] + t[3] / 2);
        boolean ok = until(15, () -> running().containsKey(name) && px(fx, fy) == frgb);
        Thread.sleep(1500);   // its first status sample
        save(frame(), name.replace(' ', '_') + "_open");
        check(id, name + ": opens from its tile", ok, ok ? "listed by the launcher, the panel on the screen"
                : "NOT open: running " + running().keySet() + String.format(", (%d,%d) %06x", fx, fy, px(fx, fy)));
        return ok;
    }

    // Closes a panel by its X (1865, 55) and checks it is gone with everything it started, the launcher in front.
    static void closeByX(String id, String name, String procs) throws Exception {
        caption(name + ": closing it by its X");
        handClick(1865, 55);
        boolean gone = until(10, () -> !running().containsKey(name));
        String[] left = {""};
        until(5, () -> (left[0] = sh("pidin -f aA | grep -E '" + procs + "' | grep -v grep").trim()).isEmpty());
        boolean back = until(5, LauncherTest::launcherBack);
        save(frame(), name.replace(' ', '_') + "_closed");
        check(id, name + ": its X closes it, nothing left, the launcher in front", gone && left[0].isEmpty() && back,
                (gone ? "gone" : "STILL listed") + ", " + (left[0].isEmpty() ? "nothing left" : "LEFT: " + left[0]) + ", "
                        + (back ? "launcher in front" : "launcher NOT in front"));
        if (!gone || !left[0].isEmpty()) System.out.println("     ended over SSH: " + endApps());
        if (!back) launcherToFront();
        Thread.sleep(3000);   // past the launcher's guard against a second start within 3 s
    }

    static void powerPanel(String id, int[] t) throws Exception {
        if (!openTile(id, POWER, t, 80, 600, 0x1b222c)) { endApps(); launcherToFront(); return; }
        boolean auto0 = until(5, () -> ocr(85, 655, 545, 75).equals("Auto") && px(80, 850) == LIT);
        check(id, POWER + ": shows Auto, its Auto button lit", auto0, "mode \"" + ocr(85, 655, 545, 75)
                + "\", link \"" + ocr(1250, 25, 260, 60) + "\", manager " + ext("mode"));

        caption(POWER + ": clicking 2400 MHz");
        handClick(504, 905);
        boolean held = until(5, () -> ext("mode").equals("semi") && ext("level").equals("0") && !ext("controller_pid").equals("0")
                && ocr(85, 655, 545, 75).contains("2400") && px(384, 850) == LIT);
        save(frame(), "OpticNerve_Power_Panel_2400");
        check(id, POWER + ": 2400 MHz holds the clock at 2400", held && ext("rate_hz").equals("2400000000"),
                "mode \"" + ocr(85, 655, 545, 75) + "\", \"" + ocr(85, 728, 545, 44) + "\"; manager " + ext("mode")
                        + ", level " + ext("level") + ", rate " + ext("rate_hz") + ", controller " + ext("controller_pid"));

        caption(POWER + ": clicking Auto");
        handClick(200, 905);
        boolean released = until(5, () -> ext("mode").equals("auto") && ext("controller_pid").equals("0")
                && ocr(85, 655, 545, 75).equals("Auto") && px(80, 850) == LIT);
        check(id, POWER + ": Auto releases the hold", released, "mode \"" + ocr(85, 655, 545, 75) + "\"; manager "
                + ext("mode") + ", controller " + ext("controller_pid"));

        caption(POWER + ": holding 2400 MHz again, then closing by the X");
        handClick(504, 905);
        until(5, () -> ext("mode").equals("semi"));
        closeByX(id, POWER, "sbengine|sb_dvfs_bridge|dvfs_hold -serve|sbpanel.sh");
        boolean auto = until(5, () -> ext("mode").equals("auto") && ext("controller_pid").equals("0"));
        check(id, POWER + ": closed while holding, the manager back in Auto", auto,
                "manager " + ext("mode") + ", controller " + ext("controller_pid") + ", rate " + ext("rate_hz"));
    }

    // More Power: the tech car's fixed pixel (960,535) 0f1e2c; its shifter: M (1620,838), + (1662,712), the Auto lane
    // (1757,838); its X (1865,50). A level is a step of the manager's list: + is one level faster, a smaller index.
    static void morePower(String id, int[] t) throws Exception {
        if (!openTile(id, MORE, t, 960, 535, 0x0f1e2c)) { endApps(); launcherToFront(); return; }
        boolean auto0 = until(5, () -> ext("mode").equals("auto") && ext("controller_pid").equals("0"));
        check(id, MORE + ": opens with the manager in Auto", auto0, "manager " + ext("mode") + ", controller " + ext("controller_pid"));

        caption(MORE + ": M on the shifter");
        handClick(1620, 838);
        boolean held = until(5, () -> ext("mode").equals("semi") && !ext("controller_pid").equals("0"));
        String l0 = ext("level");
        save(frame(), "More_Power_M");
        check(id, MORE + ": M holds a level", held, "manager " + ext("mode") + ", level " + l0 + ", rate " + ext("rate_hz"));

        caption(MORE + ": + on the shifter");
        handClick(1662, 712);
        boolean up = held && !l0.equals("0") ? until(5, () -> ext("level").equals(String.valueOf(Integer.parseInt(l0) - 1)))
                : until(5, () -> ext("level").equals("0"));
        save(frame(), "More_Power_plus");
        check(id, MORE + ": + steps one level faster", up, "level " + l0 + " -> " + ext("level") + ", rate " + ext("rate_hz"));

        caption(MORE + ": the Auto lane");
        handClick(1757, 838);
        boolean released = until(5, () -> ext("mode").equals("auto") && ext("controller_pid").equals("0"));
        check(id, MORE + ": the Auto lane releases the hold", released, "manager " + ext("mode") + ", controller " + ext("controller_pid"));

        caption(MORE + ": the muscle car");
        handClick(925, 50);
        boolean muscle = until(5, () -> px(960, 535) == 0x311c0e);
        save(frame(), "More_Power_muscle");
        check(id, MORE + ": the car button shows the muscle car", muscle, String.format("(960,535) %06x", px(960, 535)));

        caption(MORE + ": slot 1 of the H gate");
        handClick(1420, 765);
        boolean held1 = until(5, () -> ext("mode").equals("semi") && !ext("controller_pid").equals("0"));
        save(frame(), "More_Power_muscle_slot1");
        check(id, MORE + ": slot 1 holds a level", held1, "manager " + ext("mode") + ", level " + ext("level")
                + ", rate " + ext("rate_hz"));

        caption(MORE + ": A on the H gate");
        handClick(1420, 925);   // A, under 1st gear since 2026-12-08 (was the lower-right slot)
        boolean releasedA = until(5, () -> ext("mode").equals("auto") && ext("controller_pid").equals("0"));
        check(id, MORE + ": A releases the hold", releasedA, "manager " + ext("mode") + ", controller " + ext("controller_pid"));

        caption(MORE + ": slot 1 again, then closing the muscle car by the X");
        handClick(1420, 765);
        until(5, () -> ext("mode").equals("semi"));
        closeByX(id, MORE, "sbengine|sb_dvfs_bridge|dvfs_hold -serve|morepower.sh");
        boolean auto = until(5, () -> ext("mode").equals("auto") && ext("controller_pid").equals("0"));
        check(id, MORE + ": closed while holding, the manager back in Auto", auto,
                "manager " + ext("mode") + ", controller " + ext("controller_pid") + ", rate " + ext("rate_hz"));
    }

    static void demoPanel2(String id, int[] t) throws Exception {
        if (!openTile(id, DEMO2, t, 60, 580, 0x14283b)) { endApps(); launcherToFront(); return; }
        caption(DEMO2 + ": +1 three times");
        for (int i = 0; i < 3; i++) handClick(380, 905);
        boolean three = until(5, () -> ocr(430, 290, 200, 160).equals("3"));
        check(id, DEMO2 + ": +1 three times counts 3", three, "count \"" + ocr(430, 290, 200, 160) + "\"");

        caption(DEMO2 + ": the lamp");
        String lamp0 = ocr(1370, 300, 400, 100);
        handClick(1540, 905);
        boolean toggled = until(5, () -> { String l = ocr(1370, 300, 400, 100); return !l.equals(lamp0) && (l.equals("Green") || l.equals("Red")); });
        check(id, DEMO2 + ": Lamp toggles it", toggled && (lamp0.equals("Green") || lamp0.equals("Red")),
                "\"" + lamp0 + "\" to \"" + ocr(1370, 300, 400, 100) + "\"");

        caption(DEMO2 + ": typing");
        handType("hello pi 5");
        boolean typed = until(5, () -> ocr(372, 637, 1380, 96).equals("hello pi 5"));
        save(frame(), "OpticNerve_Demo_Panel_2_typed");
        check(id, DEMO2 + ": typed text appears", typed, "OCR read \"" + ocr(372, 637, 1380, 96) + "\"");

        caption(DEMO2 + ": Reset");
        handClick(960, 905);
        // OCR reads the lone 0 as O as well
        boolean zero = until(5, () -> ocr(430, 290, 200, 160).matches("[0O]"));
        check(id, DEMO2 + ": Reset sets the count to 0", zero, "count \"" + ocr(430, 290, 200, 160) + "\"");
        closeByX(id, DEMO2, "sbengine|dpanel.sh");
    }

    // TD01: whatever is left of the panel's apps is ended, the panel brought to the front; no new core dump. Apps the
    // setup found running are left running, and the panel is not raised over them (a failed SU02 or SU03 skips the
    // tests, so nothing of the test's own is left either).
    static void teardown() throws Exception {
        if (!connected) return;
        caption("Teardown: the launcher panel in front, nothing of it running");
        String ended = endApps();
        boolean back = found.isEmpty() && foundFront ? launcherToFront() : true;
        List<String> d = dumps();
        if (dumpsBefore != null) d.removeAll(dumpsBefore);
        check("TD01", "(the panel left as it was found)", ended.isEmpty() && back && d.isEmpty(),
                (ended.isEmpty() ? "nothing left running" : "ENDED over SSH: " + ended) + ", "
                        + (!found.isEmpty() || !foundFront ? "left as found (" + found.size() + " app groups kept)"
                                : back ? "panel in front" : "panel NOT in front") + ", "
                        + (d.isEmpty() ? "no new core dump" : "new core dumps " + d));
    }

    // A hand on the mouse and keyboard: the one way this test sends input (the model of host/tools/hand.py; the same
    // block in each Java test, kept identical by tests/regression/test_hand.py). The pointer glides from where it is
    // along a slightly curved path, easing in and out, at about 60 pointer events a second (0.5 to 0.8 s by distance,
    // about 1.5 px of tremor), rests 80 to 200 ms, then clicks with the button held 50 to 90 ms: OculiX's click, with
    // MoveMouseDelay 0 so that OculiX adds no move of its own, and ClickDelay set each time (OculiX resets it after
    // each click; with 0 the press and release go out together). A double or triple click holds each press 50 to
    // 90 ms, 80 to 150 ms apart. A drag holds the button along such a path. Each key is held 40 to 80 ms and comes 60
    // to 180 ms after the last, one character at a time (typed at full speed, a Developer Desktop application got some
    // characters out of order and lost others, 2026-11-17); wheel notches come 60 to 150 ms apart. The agent does not
    // report where the pointer is, so the first move of a run starts at the bottom centre of the screen. With glides false
    // (a test's choice), the pointer jumps to the target in one move and clicks without the rest; keys keep their pace.
    static final java.util.Random hand = new java.util.Random();
    static int handX = -1, handY = -1;
    static boolean glides = true;
    static { org.sikuli.basics.Settings.MoveMouseDelay = 0; }

    static void rest(double lo, double hi) throws InterruptedException {
        Thread.sleep((long) (1000 * (lo + hand.nextDouble() * (hi - lo))));
    }

    static void glide(int x, int y) throws Exception {
        org.sikuli.basics.Settings.MoveMouseDelay = 0;
        int w = s.getW(), h = s.getH();
        x = Math.max(0, Math.min(w - 1, x));
        y = Math.max(0, Math.min(h - 1, y));
        if (handX < 0) { handX = w / 2; handY = h - 1; }
        if (!glides) {
            s.getRobot().mouseMove(x, y);
            handX = x;
            handY = y;
            return;
        }
        double dist = Math.hypot(x - handX, y - handY), dur = 0, cx = x, cy = y;
        int steps = 1;
        if (dist >= 1) {
            dur = 0.5 + 0.3 * Math.min(1, dist / 1500);
            double bend = (hand.nextDouble() * 0.3 - 0.15) * dist;
            cx = (handX + x) / 2.0 - (y - handY) / dist * bend;
            cy = (handY + y) / 2.0 + (x - handX) / dist * bend;
            steps = Math.max(2, (int) (dur * 60));
        }
        for (int i = 1; i <= steps; i++) {
            double t = (double) i / steps, e = t * t * (3 - 2 * t);
            double qx = (1 - e) * (1 - e) * handX + 2 * (1 - e) * e * cx + e * e * x;
            double qy = (1 - e) * (1 - e) * handY + 2 * (1 - e) * e * cy + e * e * y;
            if (i < steps) { qx += hand.nextDouble() * 3 - 1.5; qy += hand.nextDouble() * 3 - 1.5; }
            s.getRobot().mouseMove((int) Math.max(0, Math.min(w - 1, Math.round(qx))),
                                   (int) Math.max(0, Math.min(h - 1, Math.round(qy))));
            if (dur > 0) Thread.sleep((long) (dur * 1000 / steps));
        }
        handX = x;
        handY = y;
    }

    static void handClick(int x, int y) throws Exception {
        glide(x, y);
        if (glides) rest(0.08, 0.2);
        org.sikuli.basics.Settings.ClickDelay = 0.05 + hand.nextDouble() * 0.04;
        s.click(s.newLocation(handX, handY));
    }

    // A double click (n = 2) or a triple click (n = 3), each press held 50 to 90 ms, 80 to 150 ms apart.
    static void handClicks(int x, int y, int n) throws Exception {
        glide(x, y);
        if (glides) rest(0.08, 0.2);
        for (int i = 0; i < n; i++) {
            if (i > 0) rest(0.08, 0.15);
            s.getRobot().mouseDown(org.sikuli.script.Mouse.LEFT);
            try {
                rest(0.05, 0.09);
            } finally {
                s.getRobot().mouseUp(org.sikuli.script.Mouse.LEFT);
            }
        }
    }

    static void handDrag(int x1, int y1, int x2, int y2) throws Exception {
        glide(x1, y1);
        if (glides) rest(0.08, 0.2);
        s.getRobot().mouseDown(org.sikuli.script.Mouse.LEFT);
        try {
            rest(0.1, 0.2);
            glide(x2, y2);
            if (glides) rest(0.08, 0.2);
        } finally {
            s.getRobot().mouseUp(org.sikuli.script.Mouse.LEFT);
        }
    }

    static void handType(String text) throws Exception {
        for (int i = 0; i < text.length(); i++) {
            String k = text.substring(i, i + 1);
            rest(0.06, 0.18);
            s.keyDown(k);
            try {
                rest(0.04, 0.08);
            } finally {
                s.keyUp(k);
            }
        }
    }

    static void handWheel(int direction, int notches) throws Exception {
        for (int i = 0; i < notches; i++) {
            if (i > 0) rest(0.06, 0.15);
            s.wheel(direction, 1);
        }
    }
    // One key held down (down true) or let go, after the hand's gap: for a chord, such as the agent's Q+N, whose keys
    // overlap.
    static void handKey(String k, boolean down) throws Exception {
        rest(0.06, 0.18);
        if (down) s.keyDown(k);
        else s.keyUp(k);
    }
    // (end of the hand)
}
