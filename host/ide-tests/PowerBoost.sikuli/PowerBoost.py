# PowerBoost: the Power Panel takes the clock to 2400 MHz, then back to Auto
from org.sikuli.vnc import VNCScreen
from java.lang import System, Class
Class.forName("com.tigervnc.rfb.SecurityClient").getField("secTypes").get(None).setParam("VncAuth,None")
Settings.Highlight = False
vnc = VNCScreen.start(System.getenv("ON_HOST"), 5901, System.getenv("ON_VNC_PASSWORD"), 10, 1000)
try:
    tile = "tile.png"
    vnc.click(tile)
    title = "title.png"
    vnc.wait(title, 10)
    b2400 = "b2400.png"
    vnc.click(b2400)
    clock2400 = "clock2400.png"
    vnc.wait(Pattern(clock2400).similar(0.95), 5)
    fixed = "fixed.png"
    vnc.wait(Pattern(fixed).similar(0.95), 5)
    auto = "auto.png"
    vnc.click(auto)
    clock1500 = "clock1500.png"
    vnc.wait(Pattern(clock1500).similar(0.95), 5)
    close = "close.png"
    vnc.click(close)
    vnc.wait(tile, 10)
    print("PASS: 2400 MHz on a click, then back to Auto")
finally:
    vnc.stop()