#!/usr/bin/env python3
"""480x320 touch control panel for Kuma Media Looper (3.5" SPI screens).

A separate program that talks to the looper's HTTP API. The picture is drawn with Pillow, so the browser preview
shows exactly the pixels the small screen will get. Screen and touch drivers are added once the hardware is here.

    python3 panel.py --preview 8081                      # open http://<this machine>:8081
    python3 panel.py --preview 8081 --api http://pi
    python3 panel.py --preview 8081 --demo               # made-up data, controls nothing
"""
import argparse
import io
import json
import re
import socket
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw, ImageFont

W, H = 480, 320
BG, PANEL, KEY, LINE = "#0e0f11", "#17181b", "#222327", "#34363c"
TEXT, DIM, BLUE, ORANGE, GREEN, RED = "#e8e9ec", "#8b8f98", "#169cdc", "#f0a31c", "#1d5f2c", "#d9463d"
TABS = (("play", "PLAY"), ("files", "FILES"), ("groups", "GROUPS"), ("status", "STATUS"))
ROWS = 4                                              # list rows per page
FONT_FILES = {False: ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"),
              True: ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                     "/System/Library/Fonts/Supplemental/Arial Bold.ttf")}
_fonts = {}


def font(size, bold=False):
    if (size, bold) not in _fonts:
        for path in FONT_FILES[bold]:
            try:
                _fonts[size, bold] = ImageFont.truetype(path, size)
                break
            except OSError:
                pass
        else:
            _fonts[size, bold] = ImageFont.load_default(size)
    return _fonts[size, bold]


def clock(seconds):
    s = max(0, int(seconds or 0))
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def group_label(name):
    if not name:
        return "Main"
    return "USB " + name[4:] if name.startswith("usb:") else name


class Panel:
    """Pages, scrolling and touch areas. render() draws a frame, tap() acts on the last frame drawn."""

    def __init__(self, address=""):
        self.page = "play"
        self.offset = {"files": 0, "groups": 0}
        self.hits = []                                # (box, action, argument)
        self.address = address

    # ---- drawing helpers ----
    def text(self, xy, value, size, fill=TEXT, bold=False, width=None, anchor="lm"):
        f, value = font(size, bold), str(value)
        if width and self.d.textlength(value, font=f) > width:
            while value and self.d.textlength(value + "…", font=f) > width:
                value = value[:-1]
            value += "…"
        self.d.text(xy, value, font=f, fill=fill, anchor=anchor)

    def key(self, box, action=None, arg=None, fill=KEY, outline=LINE):
        self.d.rounded_rectangle(box, radius=8, fill=fill, outline=outline)
        if action:
            self.hits.append((box, action, arg))

    def icon(self, kind, cx, cy, s=15, fill=TEXT):
        d = self.d
        tri = lambda x, w: d.polygon([(x, cy - s), (x, cy + s), (x + w, cy)], fill=fill)
        if kind == "play":
            tri(cx - s * .7, s * 1.7)
        elif kind == "pause":
            for x in (cx - s * .8, cx + s * .25):
                d.rectangle((x, cy - s, x + s * .55, cy + s), fill=fill)
        elif kind == "stop":
            d.rectangle((cx - s * .85, cy - s * .85, cx + s * .85, cy + s * .85), fill=fill)
        elif kind == "next":
            tri(cx - s * 1.2, s * 1.1)
            tri(cx - s * .1, s * 1.1)
            d.rectangle((cx + s * 1.05, cy - s, cx + s * 1.35, cy + s), fill=fill)
        elif kind == "prev":
            for x in (cx + s * 1.2, cx + s * .1):
                d.polygon([(x, cy - s), (x, cy + s), (x - s * 1.1, cy)], fill=fill)
            d.rectangle((cx - s * 1.35, cy - s, cx - s * 1.05, cy + s), fill=fill)
        elif kind in ("up", "down"):
            k = -1 if kind == "up" else 1
            d.polygon([(cx - s, cy - k * s * .5), (cx + s, cy - k * s * .5), (cx, cy + k * s * .6)], fill=fill)

    # ---- frame ----
    def render(self, status):
        img = Image.new("RGB", (W, H), BG)
        self.d, self.hits = ImageDraw.Draw(img), []
        for i, (page, label) in enumerate(TABS):
            x, on = i * 120, page == self.page
            self.d.rectangle((x, 0, x + 119, 43), fill=BG if on else PANEL)
            self.d.rectangle((x, 41, x + 119, 43), fill=BLUE if on else LINE)
            self.text((x + 60, 21), label, 16, BLUE if on else DIM, True, anchor="mm")
            self.hits.append(((x, 0, x + 119, 43), "page", page))
        if status is None:
            self.text((240, 160), "Looper is not responding", 22, ORANGE, True, anchor="mm")
            self.text((240, 195), self.address, 16, DIM, anchor="mm")
        else:
            getattr(self, "page_" + self.page)(status)
        return img

    def page_play(self, s):
        slideshow = s.get("slideshow")
        self.d.rounded_rectangle((8, 52, 471, 112), radius=6, fill="#000", outline=ORANGE)
        self.text((18, 72), s.get("current") or "Nothing playing", 21, TEXT, True, width=444)
        info = group_label(s.get("group")) + ("  ·  crossfade slideshow" if slideshow else "")
        if s.get("preparing"):
            info = s["preparing"]
        if s.get("display") is False:
            info = "No display connected"
        self.text((18, 97), info, 13, ORANGE if s.get("preparing") or s.get("display") is False else DIM, width=444)
        duration, position = s.get("duration") or 0, s.get("position") or 0
        self.text((8, 140), clock(position), 36, BLUE, True)
        self.text((196, 146), "/ " + clock(duration), 16, DIM)
        one = s.get("mode") == "one"
        self.key((344, 120, 471, 162), "mode", "all" if one else "one", fill=BLUE if one else KEY)
        self.text((407, 141), "LOOP ONE" if one else "LOOP ALL", 15, TEXT, True, anchor="mm")
        self.d.rounded_rectangle((8, 174, 471, 188), radius=7, fill="#000")
        if duration:
            self.d.rounded_rectangle((8, 174, 8 + max(14, 463 * min(1, position / duration)), 188), radius=7, fill=BLUE)
        playing = s.get("playing")
        for i, (icon, action) in enumerate((("prev", "prev"), ("pause" if playing else "play", "toggle"),
                                            ("stop", "stop"), ("next", "next"))):
            x = 8 + i * 117
            self.key((x, 200, x + 112, 311), action, fill=GREEN if action == "toggle" else KEY)
            self.icon(icon, x + 56, 255, 22)

    def listing(self, name, items, row):
        """Shared scrolling list: big rows on the left, page up / down keys on the right."""
        top = self.offset[name] = max(0, min(self.offset[name], (len(items) - 1) // ROWS * ROWS))
        for n, item in enumerate(items[top:top + ROWS]):
            y = 52 + n * 66
            row(top + n, item, y)
        if not items:
            self.text((200, 170), "Empty", 20, DIM, anchor="mm")
        for kind, y, step in (("up", 52, -ROWS), ("down", 183, ROWS)):
            usable = 0 <= top + step < len(items)
            self.key((404, y, 471, y + 125), "scroll" if usable else None, (name, step))
            self.icon(kind, 437, y + 62, 16, TEXT if usable else LINE)

    def page_files(self, s):
        current = s.get("current")

        def row(i, name, y):
            on = name == current
            self.key((8, y, 395, y + 60), "play", i, fill=GREEN if on else KEY)
            self.d.rounded_rectangle((16, y + 12, 52, y + 48), radius=5, fill=ORANGE if on else "#000")
            self.text((34, y + 30), i, 16, "#000" if on else TEXT, True, anchor="mm")
            self.text((64, y + 30), name, 19, width=320)

        self.listing("files", s.get("files") or [], row)

    def page_groups(self, s):
        def row(i, name, y):
            on = name == s.get("group")
            self.key((8, y, 395, y + 60), "group", name, fill=BLUE if on else KEY)
            self.text((24, y + 30), group_label(name), 21, bold=True, width=355)

        self.listing("groups", s.get("groups") or [], row)

    def page_status(self, s):
        p = s.get("player") or {}
        v = p.get("video") or {}
        screen = f"{p['width']} × {p['height']} @ {round(p.get('refresh') or 0)} Hz" if p.get("width") else "no signal"
        source = f"{v.get('codec', '')} {v['width']} × {v['height']}" if v.get("width") else "–"
        decoding = "–" if not v or v.get("still") else "hardware" if v.get("hardware") else "software"
        temp = p.get("temp")
        rows = (("Address", self.address, BLUE),
                ("Screen", screen, TEXT if p.get("width") else ORANGE),
                ("Source", source, TEXT),
                ("Decoding", decoding, ORANGE if decoding == "software" else TEXT),
                ("Dropped", f"{v['dropped']} frames" if "dropped" in v else "–", ORANGE if v.get("dropped") else TEXT),
                ("CPU temp", f"{temp:.0f} °C" if temp else "–", RED if temp and temp >= 80 else TEXT))
        for n, (label, value, colour) in enumerate(rows):
            y = 72 + n * 43
            self.text((14, y), label, 17, DIM)
            self.text((132, y), value, 20, colour, True, width=336)
            if n < len(rows) - 1:
                self.d.line((8, y + 21, 471, y + 21), fill=LINE)

    # ---- touch ----
    def tap(self, x, y):
        """Returns (action, argument) for the looper, or None if only the panel itself changed."""
        for (x0, y0, x1, y1), action, arg in self.hits:
            if x0 <= x <= x1 and y0 <= y <= y1:
                if action == "page":
                    self.page = arg
                elif action == "scroll":
                    self.offset[arg[0]] += arg[1]
                else:
                    return action, arg
                break
        return None


class Looper:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def status(self):
        try:
            with urllib.request.urlopen(self.url + "/api/status", timeout=4) as r:
                return json.load(r)
        except (OSError, ValueError):
            return None

    def do(self, action, arg):
        req = urllib.request.Request(f"{self.url}/api/{action}", json.dumps({"arg": arg}).encode(),
                                     {"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=15).close()
        except OSError as e:
            print("panel:", action, e)


class Demo:
    """Stand-in for the looper, for working on the design without touching a real player."""

    def __init__(self):
        names = [f"CAM_{i}.png" for i in range(1, 9)] + ["opening_titles_with_a_very_long_file_name_v3_final.mp4"]
        self.s = {"files": names, "groups": ["", "Lop 1", "usb:DENON"], "group": "usb:DENON", "current": names[2],
                  "playing": True, "slideshow": True, "position": 12.0, "duration": 40.0, "mode": "all",
                  "display": True, "preparing": None,
                  "player": {"width": 1920, "height": 1080, "refresh": 60.0, "temp": 57.0,
                             "video": {"codec": "H.264", "width": 1920, "height": 1080, "still": False,
                                       "hardware": True, "dropped": 0}}}

    def status(self):
        return self.s

    def do(self, action, arg):
        s, names = self.s, self.s["files"]
        i = names.index(s["current"]) if s["current"] in names else 0
        if action == "toggle":
            s["playing"] = not s["playing"]
            s["current"] = s["current"] or names[0]
        elif action == "stop":
            s.update(playing=False, current=None, position=0)
        elif action in ("next", "prev"):
            s["current"] = names[(i + (1 if action == "next" else -1)) % len(names)]
        elif action == "play":
            s.update(current=names[arg], playing=True)
        elif action in ("mode", "group"):
            s[action] = arg


def local_address(api):
    """Address to show on the status page: the one to type into a browser."""
    host = re.sub(r"^\w+://|/.*$", "", api)
    if host.split(":")[0] in ("localhost", "127.0.0.1"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))          # no traffic: only picks the outgoing interface
            host = s.getsockname()[0] + ":" + (host.split(":") + ["80"])[1]
        except OSError:
            pass
        finally:
            s.close()
    return host


PAGE = b"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Looper panel preview</title>
<style>body{background:#303236;color:#aaa;font:14px system-ui;text-align:center;margin:20px}
img{width:min(960px,100%);aspect-ratio:3/2;border:12px solid #000;border-radius:14px;box-sizing:content-box;
max-width:calc(100% - 24px);cursor:pointer;user-select:none}label{display:block;margin-top:10px}</style>
<img id="s" alt="panel" draggable="false"><div>Preview of the 480 &times; 320 panel - click to touch</div>
<label><input type="checkbox" id="real"> actual pixel size</label>
<script>
const s=document.getElementById('s');let busy=false;
async function draw(){if(busy)return;busy=true;try{const b=await (await fetch('/frame.png')).blob(),old=s.src;
s.src=URL.createObjectURL(b);if(old)setTimeout(()=>URL.revokeObjectURL(old),500)}finally{busy=false}}
s.onclick=async e=>{const r=s.getBoundingClientRect(),w=r.width-24,h=r.height-24;
await fetch('/tap?x='+Math.round((e.clientX-r.left-12)*480/w)+'&y='+Math.round((e.clientY-r.top-12)*320/h),{method:'POST'});draw()};
document.getElementById('real').onchange=e=>s.style.width=e.target.checked?'480px':'';
draw();setInterval(draw,500);
</script>"""


def preview(port, panel, looper):
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/frame.png"):
                status, buf = looper.status(), io.BytesIO()
                with lock:
                    panel.render(status).save(buf, "PNG")
                self.reply(buf.getvalue(), "image/png")
            elif self.path == "/":
                self.reply(PAGE, "text/html; charset=utf-8")
            else:
                self.send_error(404)

        def do_POST(self):
            m = re.match(r"/tap\?x=(-?\d+)&y=(-?\d+)$", self.path)
            if not m:
                return self.send_error(404)
            with lock:
                act = panel.tap(int(m[1]), int(m[2]))
            if act:
                looper.do(*act)
            self.reply(b"{}", "application/json")

        def log_message(self, *args):
            pass

    print(f"Panel preview on http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--api", default="http://127.0.0.1", help="looper web address")
    p.add_argument("--preview", type=int, metavar="PORT", required=True, help="show the panel in a browser")
    p.add_argument("--demo", action="store_true", help="made-up data instead of a real looper")
    a = p.parse_args()
    address = "192.168.0.50" if a.demo else local_address(a.api)
    preview(a.preview, Panel(address), Demo() if a.demo else Looper(a.api))


if __name__ == "__main__":
    main()
