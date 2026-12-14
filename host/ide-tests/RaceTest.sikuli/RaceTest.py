# RaceTest: the CPU race (dvfs/qnx/race_panel.c) as a test: click Start, wait for DONE, report the time. The race's
# work is fixed, so its time follows the clock: run it once at 1500 MHz and once at 2400 MHz (the demo video's race).
# Needs race_panel running on the target (started over SSH, see dvfs/README.md), ON_HOST and ON_VNC_PASSWORD in the
# environment, and the agent on port 5901.
from org.sikuli.vnc import VNCScreen
from java.lang import System, Class
import time
Class.forName("com.tigervnc.rfb.SecurityClient").getField("secTypes").get(None).setParam("VncAuth,None")
Settings.Highlight = False
vnc = VNCScreen.start(System.getenv("ON_HOST"), 5901, System.getenv("ON_VNC_PASSWORD"), 10, 1000)
try:
    race = "race.png"
    vnc.wait(race, 10)
    start = "start.png"
    t0 = time.time()
    vnc.click(start)
    done = "done.png"
    vnc.wait(Pattern(done).similar(0.9), 60)
    print("PASS: the race is DONE after %.1f s" % (time.time() - t0))
finally:
    vnc.stop()
