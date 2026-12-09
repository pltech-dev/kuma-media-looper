#!/usr/bin/env python3
"""Kuma Media Looper: mpv video looper with web UI (Flask) and OSC control."""
import hashlib
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_server import ThreadingOSCUDPServer
from pythonosc.udp_client import SimpleUDPClient
from werkzeug.serving import make_server

BASE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("LOOPER_CONFIG", BASE / "config.json"))
DEFAULTS = {
    "media_dir": str(BASE / "media"),
    "web_port": 8080,
    "osc_port": 9000,
    "mdns": True,                  # announce the web UI and OSC on the local network (Bonjour)
    "osc_feedback": None,          # e.g. ["192.168.1.50", 9001] -> sends /status messages
    "mode": "all",                 # "all" = loop whole playlist, "one" = loop current file
    "volume": 100,
    "autoplay": True,
    "boot_group": "first",         # what starts after a reboot: "first" = the group in slot 1, "last" = the one used last
    "direct": False,               # H.265 straight to a hardware plane: smooth wide/50 fps, no GPU effects
    "usb_dir": "/media/usb",       # where usb-setup.sh mounts drives (read-only)
    "usb_autoplay": True,          # switch to a USB drive when it is plugged in, back when removed
    "prev_group": "",
    "usb_match_resolution": True,  # switch the screen to the USB media's size if the screen offers that mode
    "usb_crossfade": 0.5,          # USB image slideshow: real cross-dissolve, seconds (0 = off)
    "trim": {},                    # "group/file" -> [in, out] seconds
    "order": {},                   # per group: file names in the order set in the web UI
    "group_order": [],             # group (folder) names in the order set in the web UI; new folders go last, A-Z
    "group": "",                   # active group = sub-folder of media_dir ("" = loose files)
    "fade": 0.5,                   # fade through black between items, seconds (0 = hard cut)
    "convert": True,               # re-encode uploaded video that is not already H.264 <= target (needs ffmpeg)
    "target_width": 1920,
    "target_height": 1080,
    "target_fps": 60,
    "target_bitrate": "12M",
    "resolution": "auto",          # "auto" or "WxH" / "WxH@Hz"; custom modes need set-resolution.sh
    "scaling": "fit",              # fit | fillh | fillv | stretch (fill H+V) | fill (crop) | native (1:1)
    "rotate": 0,                  # 0 / 90 / 180 / 270 (portrait = 90 or 270)
    "image_duration": 10,          # seconds per PNG/JPG when several files are in the loop
    "ipc_socket": "/tmp/looper-mpv.sock",
    # Pi 4/5 on a console (no desktop): drm output. Change if you run under X/Wayland.
    "mpv_args": ["--profile=fast", "--vo=gpu", "--gpu-context=drm", "--hwdec=drm,v4l2m2m-copy,auto-safe", "--fs",
                 "--no-terminal", "--idle=yes", "--force-window=yes",
                 "--no-osc", "--no-input-default-bindings", "--really-quiet"],
    "audio_device": None,          # e.g. "alsa/hdmi:CARD=vc4hdmi0,DEV=0" (mpv --audio-device=help)
}
EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".mpg", ".mpeg", ".ts",
        ".mp3", ".wav", ".flac", ".jpg", ".jpeg", ".png"}


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    return cfg


def save_config():
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))


cfg = load_config()
ov = {}                            # temporary overrides while a USB drive is active (never saved)
_usb_gen = 0


def effective_res():
    return ov.get("resolution") or cfg["resolution"]


def effective_mode():
    return "all" if ov.get("force_all") else cfg["mode"]
MEDIA = Path(cfg["media_dir"])
MEDIA.mkdir(parents=True, exist_ok=True)


class Mpv:
    """Minimal mpv JSON-IPC client; restarts mpv if it dies."""

    def __init__(self):
        self.proc = None
        self.sock = None
        self.lock = threading.Lock()
        self.rid = 0
        self.buf = b""
        self.res = None

    def start(self):
        path = cfg["ipc_socket"]
        if os.path.exists(path):
            os.unlink(path)
        args = ["mpv", *cfg["mpv_args"], f"--input-ipc-server={path}", f"--volume={cfg['volume']}"]
        if cfg["direct"]:
            args.append("--gpu-hwdec-interop=drmprime-overlay")
        self.res = effective_res()
        mode = find_mode(self.res)
        if mode is not None:
            args.append(f"--drm-mode={mode['index']}")
        if cfg["audio_device"]:
            args.append(f"--audio-device={cfg['audio_device']}")
        self.proc = subprocess.Popen(args)
        for _ in range(100):
            if os.path.exists(path):
                break
            time.sleep(0.1)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(2)
        self.sock.connect(path)
        self.buf = b""

    def cmd(self, *args):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self.start()
            self.rid += 1
            rid = self.rid
            try:
                self.sock.sendall(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
                while True:
                    while b"\n" not in self.buf:
                        chunk = self.sock.recv(65536)
                        if not chunk:
                            raise ConnectionError
                        self.buf += chunk
                    line, self.buf = self.buf.split(b"\n", 1)
                    msg = json.loads(line)
                    if msg.get("request_id") == rid:
                        return msg.get("data") if msg.get("error") == "success" else None
            except (OSError, ConnectionError):
                try:
                    self.proc.kill()
                except Exception:
                    pass
                self.proc = None
                return None

    def restart(self):
        with self.lock:
            if self.proc is not None:
                self.proc.terminate()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
                self.proc = None

    def get(self, prop):
        return self.cmd("get_property", prop)

    def set(self, prop, val):
        return self.cmd("set_property", prop, val)


# ---- display modes ----
RES_RE = re.compile(r"^(\d{3,4})x(\d{3,4})(?:@(\d+(?:\.\d+)?))?$")


def drm_modes():
    """Progressive modes of the connected screen as reported by mpv."""
    try:
        out = subprocess.run(["mpv", "--drm-mode=help"], capture_output=True, text=True, timeout=8)
    except Exception:
        return []
    found = re.findall(r"Mode (\d+): (\d+)x(\d+)(i?) \(\d+x\d+i?@([\d.]+)Hz\)", out.stdout + out.stderr)
    return [{"index": int(i), "w": int(w), "h": int(h), "hz": float(hz)}
            for i, w, h, il, hz in found if not il]


def find_mode(res):
    """Mode matching "WxH[@Hz]", or None (= leave the screen's preferred mode)."""
    m = RES_RE.match(str(res))
    if not m:
        return None
    w, h, hz = int(m[1]), int(m[2]), float(m[3]) if m[3] else None
    c = [x for x in drm_modes() if x["w"] == w and x["h"] == h]
    if hz:
        c = sorted((x for x in c if abs(x["hz"] - hz) < 1), key=lambda x: abs(x["hz"] - hz))
    return c[0] if c else None


def apply_scaling():
    sc = cfg["scaling"]
    mpv.set("keepaspect", sc != "stretch")
    mpv.set("video-unscaled", sc == "native")
    mpv.set("panscan", wanted_panscan())


def wanted_panscan():
    """0 = fit inside the screen, 1 = cover it. fillh / fillv cover only if that axis has bars."""
    sc = cfg["scaling"]
    if sc == "fill":
        return 1.0
    if sc not in ("fillh", "fillv"):
        return 0.0
    v, sw, sh = mpv.get("video-params"), mpv.get("osd-width"), mpv.get("osd-height")
    if not v or not sw or not sh:
        return 0.0
    w, h = v["dw"], v["dh"]
    if int(v.get("rotate") or 0) % 180:         # already includes the user rotation
        w, h = h, w
    narrower = w / h < sw / sh                  # fitted picture leaves bars left and right
    return 1.0 if narrower == (sc == "fillh") else 0.0


def keep_trim_loop():
    """A file that repeats itself (loop one / only file) would restart at 0, so hold it in an A-B loop."""
    path = mpv.get("path")
    t = trim_of(os.path.basename(path)) if path else None
    if t and not showing() and (effective_mode() == "one" or len(files()) == 1):
        want = (t[0], max(t[0] + 0.1, t[1] - 0.06))       # jump back just before the end is reached
    else:
        want = ("no", "no")
    for prop, v in zip(("ab-loop-a", "ab-loop-b"), want):
        have = mpv.get(prop)
        if (have != v) if "no" in (v, have) else abs(float(have) - v) > 0.01:
            mpv.set(prop, v)


def scaling_watcher():
    """fillh / fillv depend on each file's shape, so re-evaluate while playing."""
    while True:
        time.sleep(0.1)
        try:
            keep_trim_loop()
            if cfg["scaling"] in ("fillh", "fillv"):
                want = wanted_panscan()
                if mpv.get("panscan") != want:
                    mpv.set("panscan", want)
        except Exception as e:
            print("scaling watcher:", e, file=sys.stderr)


mpv = Mpv()


def _media_in(d):
    try:                                       # a USB drive can vanish at any moment
        return sorted((p.name for p in d.iterdir()          # "._x" = macOS metadata, not media
                       if p.suffix.lower() in EXTS and not p.name.startswith(".") and p.is_file()),
                      key=str.lower)
    except OSError:
        return []


def usb_drives():
    root = Path(cfg["usb_dir"])
    try:
        return sorted(p.name for p in root.iterdir() if os.path.ismount(p) and not stale_mount(p))
    except OSError:
        return []


def stale_mount(path):
    """True if the drive behind this mount point is gone (pulled out while busy)."""
    try:
        for line in Path("/proc/mounts").read_text().splitlines():
            src, target = line.split()[:2]
            if target == str(path) and src.startswith("/dev/sd"):
                return not Path("/sys/class/block", os.path.basename(src)).exists()
    except OSError:
        pass
    return False


def usb_groups(drive):
    """"usb:NAME" for media in the drive's top folder, "usb:NAME/folder" for each folder with media."""
    base = Path(cfg["usb_dir"]) / drive
    out = [f"usb:{drive}"] if _media_in(base) else []
    try:
        subs = sorted((p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")),
                      key=lambda p: p.name.lower())
    except OSError:
        subs = []
    return out + [f"usb:{drive}/{p.name}" for p in subs if _media_in(p)]


def is_usb(group):
    return group.startswith("usb:")


def group_path(g):
    if is_usb(g):
        return Path(cfg["usb_dir"]) / g[4:]
    return MEDIA / g if g else MEDIA


def groups():
    """Groups = sub-folders of media/. Loose files in media/ form the group "" (shown as 'root')."""
    g = sorted((p.name for p in MEDIA.iterdir() if p.is_dir() and not p.name.startswith(".")),
               key=str.lower)
    if _media_in(MEDIA) or not g:
        g.insert(0, "")
    pos = {n: i for i, n in enumerate(cfg.get("group_order", []))}
    g.sort(key=lambda n: pos.get(n, len(pos)))                      # stable: unlisted groups keep their A-Z order
    for drive in usb_drives():
        g += usb_groups(drive)
    return g


def group_dir():
    g = cfg.get("group", "")
    if g not in groups():
        g = groups()[0]
        cfg["group"] = g
    return group_path(g)


def files():
    """Files of the active group: user-defined order first, new files after it alphabetically."""
    names = _media_in(group_dir())
    pos = {n: i for i, n in enumerate(cfg["order"].get(cfg.get("group", ""), []))}
    return sorted(names, key=lambda n: pos.get(n, len(pos)))       # stable sort


def trim_of(name):
    return cfg["trim"].get(f"{cfg.get('group', '')}/{name}")


def queue_file(name, flag):
    path, t = str(group_dir() / name), trim_of(name)
    if t:
        mpv.cmd("loadfile", path, flag, -1, {"start": f"{t[0]:.3f}", "end": f"{t[1]:.3f}"})
    else:
        mpv.cmd("loadfile", path, flag)


def showing():
    """Path of the rendered USB slideshow if it is what should be on screen."""
    return ov.get("show") if ov.get("usb") == cfg.get("group") else None


def refresh_queue():
    """Rebuild what mpv plays next, without interrupting the current file."""
    path = mpv.get("path")
    if not path or showing():
        return
    names, cur = files(), os.path.basename(path)
    if cur in names:
        i = names.index(cur)
        names = names[i + 1:] + names[:i]
    mpv.cmd("playlist-clear")                                      # keeps the current entry
    for n in names:
        queue_file(n, "append")
    apply_mode()


# ---- fade through black (brightness -100 = black) ----
FADE_STEPS = 20
_fade_lock = threading.Lock()
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}


def fade_to(level, seconds):
    if seconds <= 0:
        mpv.set("brightness", level)
        return
    start = mpv.get("brightness") or 0
    for i in range(1, FADE_STEPS + 1):
        mpv.set("brightness", start + (level - start) * i / FADE_STEPS)
        time.sleep(seconds / FADE_STEPS)


def with_fade(fn):
    """Fade the running picture out, run fn (switch file/group), the watcher fades the new one in."""
    f = float(cfg["fade"])
    if f > 0 and mpv.get("path") and not mpv.get("pause"):
        with _fade_lock:
            fade_to(-100, f)
            fn()
    else:
        fn()


def fade_watcher():
    """Background loop: fade out at the end of each item (playlist mode), fade in on every new item."""
    last_path, last_pos = None, 0.0
    while True:
        time.sleep(0.05)
        try:
            f = float(cfg["fade"])
            path, pos = mpv.get("path"), mpv.get("time-pos")
            if f <= 0:
                if (mpv.get("brightness") or 0) != 0:
                    mpv.set("brightness", 0)
                last_path, last_pos = path, pos or 0.0
                continue
            if path is None:
                last_path = None
                continue
            wrapped = pos is not None and pos < last_pos - 0.5
            seamless = bool(showing()) or effective_mode() == "one" or (wrapped and len(files()) == 1)
            new_item = path != last_path or (wrapped and not seamless)
            last_path, last_pos = path, pos if pos is not None else last_pos
            if new_item and _fade_lock.acquire(blocking=False):
                try:
                    mpv.set("brightness", -100)
                    fade_to(0, f)
                finally:
                    _fade_lock.release()
                continue
            if effective_mode() == "all" and not showing() and not ov.get("pending") and pos is not None and not _fade_lock.locked():
                dur = mpv.get("duration")
                t = trim_of(os.path.basename(path))
                if t:
                    dur = t[1]
                if dur is None and Path(path).suffix.lower() in IMAGE_EXTS and len(files()) > 1:
                    dur = float(cfg["image_duration"])
                if dur and dur - pos < f and (len(files()) > 1):
                    mpv.set("brightness", -100 * (1 - max(dur - pos, 0) / f))
        except Exception as e:
            print("fade watcher:", e, file=sys.stderr)


def apply_mode():
    names = files()
    lone_video = len(names) == 1 and Path(names[0]).suffix.lower() not in IMAGE_EXTS
    mpv.set("loop-file", "inf" if effective_mode() == "one" or lone_video or showing() else "no")
    mpv.set("loop-playlist", "inf")
    # a lone image stays on screen forever; with several files images show for image_duration s
    mpv.set("image-display-duration", "inf" if len(names) == 1 or ov.get("pending") else cfg["image_duration"])
    mpv.set("video-rotate", int(cfg["rotate"]))
    apply_scaling()


def load_playlist(start=0):
    names = files()
    if not names:
        mpv.cmd("stop")
        return
    if showing():
        mpv.cmd("loadfile", showing(), "replace")
    else:
        start = max(0, min(start, len(names) - 1))
        order = names[start:] + names[:start]   # chosen file first, then wrap around
        queue_file(order[0], "replace")
        for n in order[1:]:
            queue_file(n, "append")
    mpv.set("pause", False)
    apply_mode()


def play_name(name):
    names = files()
    if name in names:
        load_playlist(names.index(name))
        return True
    return False


# ---------------- upload + optional conversion ----------------
import queue
import shutil

INCOMING = MEDIA / ".incoming"
INCOMING.mkdir(exist_ok=True)
_jobs = queue.Queue()
_busy = []            # names waiting or being converted (shown in the web UI)
AV_EXTS = EXTS - IMAGE_EXTS - {".mp3", ".wav", ".flac"}


def probe(path):
    """Return (codec, width, height, fps) of the first video stream, or None."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,width,height,avg_frame_rate", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30).stdout
        st = json.loads(out)["streams"][0]
        n, d = st["avg_frame_rate"].split("/")
        return st["codec_name"], int(st["width"]), int(st["height"]), float(n) / (float(d or 1) or 1)
    except Exception:
        return None


_detail_cache = {}


def probe_detail(path):
    """codec, profile, pixel format, size and fps of the first video stream (cached per file)."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _detail_cache:
        return _detail_cache[key]
    d = None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,profile,pix_fmt,width,height,avg_frame_rate", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30).stdout
        s = json.loads(out)["streams"][0]
        n, _, dn = s.get("avg_frame_rate", "0/1").partition("/")
        d = {"codec": s["codec_name"], "profile": s.get("profile", ""), "pix_fmt": s.get("pix_fmt", ""),
             "w": int(s["width"]), "h": int(s["height"]), "fps": float(n) / (float(dn or 1) or 1)}
    except Exception:
        pass
    if len(_detail_cache) > 500:
        _detail_cache.clear()
    _detail_cache[key] = d
    return d


def _pi_model():
    try:
        return Path("/proc/device-tree/model").read_text().strip("\0 \n")
    except OSError:
        return ""


PI5 = "Raspberry Pi 5" in _pi_model()
CPU_SPEED = 2.0 if PI5 else 1.0     # Pi 5 CPU is roughly 2-2.5x a Pi 4 (estimate; the Pi 4 numbers below are measured)
# what one Pi 4 decodes in software, in megapixels per second (1080p25 = 52): ffmpeg, 4 threads
CPU_CAP = {"prores": {"Proxy": 79, "LT": 63, "Standard": 54, "HQ": 48, "4444": 19, "4444 XQ": 15},
           "dnxhd": 76, "hap": 82, "vp9": 56, "av1": 30, "h264": 100, "hevc": 60, "mjpeg": 44}


def hw_decoded(d):
    """True if the video block of the Pi decodes this stream (H.264 only on the Pi 4, H.265 on both)."""
    c, pf, w, h = d["codec"], d["pix_fmt"], d["w"], d["h"]
    if c == "h264":
        return not PI5 and pf in ("yuv420p", "yuvj420p") and w <= 1920 and h <= 1088 and d["fps"] <= 60.5
    if c == "hevc":
        return pf in ("yuv420p", "yuv420p10le") and w <= 4096 and h <= 2176
    return c == "mjpeg" and not PI5


def cpu_headroom(d):
    """How many times faster than real time the CPU decodes this stream (about; below 1.15 it is not safe)."""
    cap = CPU_CAP.get(d["codec"], 100)
    if isinstance(cap, dict):
        cap = cap.get(d["profile"], 48)
    rate = d["w"] * d["h"] * max(d["fps"], 1) / 1e6
    return cap * CPU_SPEED / rate


def prores_ok(d):
    """ProRes the CPU can decode in real time (on a Pi 4: Proxy and LT at 1080p25): kept as uploaded."""
    return bool(d) and d["codec"] == "prores" and cpu_headroom(d) >= 1.15


def decode_note(d):
    """(label, level) for the file list: level "" = hardware decoder, "cpu" = software but fine, "heavy" = will stutter."""
    if not d:
        return "", ""
    names = {"prores": "ProRes " + d["profile"], "av1": "AV1", "vp9": "VP9", "dnxhd": "DNxHD/HR", "hap": "HAP",
             "h264": "H.264", "hevc": "H.265", "mjpeg": "MJPEG", "mpeg2video": "MPEG-2", "mpeg4": "MPEG-4"}
    name = names.get(d["codec"], d["codec"]).strip()
    if hw_decoded(d):
        return name, ""
    if cpu_headroom(d) < 1.15:
        return name + " · too heavy for the CPU", "heavy"
    return name + " · CPU decode", "cpu"


def needs_convert(path):
    if not cfg["convert"] or not shutil.which("ffmpeg") or path.suffix.lower() not in AV_EXTS:
        return False
    info = probe(path)
    if info is None:
        return True
    codec, w, h, fps = info
    if codec == "prores" and prores_ok(probe_detail(path)):
        return False                                      # ProRes the CPU can handle: kept as it is
    if fps > cfg["target_fps"] + 0.5:
        return True
    if codec == "hevc" and w <= 4096 and h <= 2176:       # Pi 4 decodes HEVC in hardware
        return False
    m = RES_RE.match(str(cfg["resolution"]))
    if m and int(m[1]) > cfg["target_width"] and w <= int(m[1]) and h <= int(m[2]):
        return False                                      # made for a wide custom canvas: keep as is
    return not (codec == "h264" and w <= cfg["target_width"] and h <= cfg["target_height"])


def convert(src, dst):
    w, h = cfg["target_width"], cfg["target_height"]
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={cfg['target_fps']}")
    cmd = ["nice", "-n", "19", "ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", vf,
           "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-b:v", str(cfg["target_bitrate"]), "-c:a", "aac", "-b:a", "128k", "-f", "mp4", str(dst)]
    return subprocess.run(cmd).returncode == 0


def worker():
    while True:
        src, group_path, name = _jobs.get()
        try:
            final = group_path / name
            if needs_convert(src):
                final = group_path / (Path(name).stem + ".mp4")
                part = group_path / (final.name + ".part")
                if convert(src, part):
                    part.replace(final)
                    src.unlink(missing_ok=True)
                else:
                    part.unlink(missing_ok=True)
                    print("conversion failed, keeping original:", name, file=sys.stderr)
                    shutil.move(str(src), final)
            else:
                shutil.move(str(src), final)
            if group_path == group_dir() and mpv.get("path") is not None:
                refresh_queue()                               # joins the running loop
            elif group_path == group_dir():
                load_playlist(0)
        except Exception as e:
            print("upload worker:", e, file=sys.stderr)
        finally:
            if name in _busy:
                _busy.remove(name)
            _jobs.task_done()


def display_connected():
    """False only if the kernel lists display connectors and none of them has a screen."""
    st = list(Path("/sys/class/drm").glob("card*-*/status"))
    st = [p for p in st if "Writeback" not in str(p)]
    return not st or any(p.read_text().strip() == "connected" for p in st)


def display_watcher():
    """Start playback when a screen is plugged in (mpv cannot open video without one)."""
    was = display_connected()
    while True:
        time.sleep(2)
        try:
            now = display_connected()
            if now and not was and cfg["autoplay"]:
                time.sleep(2)              # let the mode setting settle
                load_playlist(0)
            was = now
        except Exception as e:
            print("display watcher:", e, file=sys.stderr)


def match_mode(w, h, fps):
    """Screen mode with the media's size, else the nearest one of the same shape (e.g. 1970x1104 ->
    1920x1080); refresh closest to a multiple of the frame rate. None = nothing suitable, keep as is."""
    modes = drm_modes()
    c = [m for m in modes if (m["w"], m["h"]) == (w, h)]
    if not c:
        near = [m for m in modes if abs(m["w"] / m["h"] / (w / h) - 1) < 0.03
                and 0.8 <= m["w"] * m["h"] / (w * h) <= 1.25]
        if not near:
            return None
        w, h = min(((m["w"], m["h"]) for m in near), key=lambda s: abs(math.log(s[0] * s[1] / (w * h))))
        c = [m for m in near if (m["w"], m["h"]) == (w, h)]
    def score(m):
        k = m["hz"] / fps if fps > 1 else 1
        return (round(abs(k - round(k)), 2), -m["hz"])
    return f"{w}x{h}@{min(c, key=score)['hz']:g}"


def switch_group(name):
    global _usb_gen
    cfg["group"] = name
    save_config()
    _usb_gen += 1
    ov.clear()
    names = files()
    if is_usb(name) and names:
        ov.update(usb=name, force_all=True)
        info = probe(group_dir() / names[0])
        if cfg["usb_match_resolution"] and info:
            w, h = info[1], info[2]
            if int(cfg["rotate"]) % 180:
                w, h = h, w
            fps = 0 if Path(names[0]).suffix.lower() in IMAGE_EXTS else info[3]
            res = match_mode(w, h, fps)
            if res:
                ov["resolution"] = res
    if mpv.res != effective_res():
        mpv.restart()
    wanted = slideshow_wanted(names)
    if wanted:
        ov["pending"] = True                                  # hold the first image until rendered
    load_playlist(0)
    if wanted:
        start_render(names)


def slideshow_wanted(names):
    return (is_usb(cfg.get("group", "")) and len(names) > 1 and float(cfg["usb_crossfade"]) > 0
            and all(Path(n).suffix.lower() in IMAGE_EXTS for n in names))


def start_render(names):
    ov["progress"] = "Preparing crossfade slideshow"
    threading.Thread(target=build_slideshow, args=(_usb_gen, group_dir(), names), daemon=True).start()


def rebuild_slideshow():
    """Call after anything that changes the show: order, timing, rotation, resolution."""
    global _usb_gen
    names = files()
    wanted = slideshow_wanted(names)
    if not wanted and not ov.get("show"):
        return False
    _usb_gen += 1                                             # abandons a render in progress
    if wanted:
        ov["pending"] = not ov.get("show")
        apply_mode()
        start_render(names)
    else:
        for k in ("show", "pending", "progress"):
            ov.pop(k, None)
        load_playlist(0)
    return True


def show_slot():
    """Index of the image the slideshow is on."""
    n = len(ov.get("names") or [1])
    return min(n - 1, int((mpv.get("time-pos") or 0) // ov.get("slide", 10)))


def seek_slot(i):
    mpv.cmd("seek", (i % len(ov["names"])) * ov["slide"] + 0.01, "absolute+exact")
    mpv.set("pause", False)


SLIDES = BASE / "cache" / "slides"
_slide_lock = threading.Lock()


def build_slideshow(gen, folder, names):
    """Render images into one seamless video with real cross-dissolves (mpv cannot blend two files)."""
    try:
        with _slide_lock:
            time.sleep(2)                                      # screen mode has settled
            w, h = mpv.get("osd-width") or 1920, mpv.get("osd-height") or 1080
            if int(cfg["rotate"]) % 180:
                w, h = h, w
            w, h = min(w, 4096) // 2 * 2, min(h, 2160) // 2 * 2
            slide, xf, fps = float(cfg["image_duration"]), float(cfg["usb_crossfade"]), 25
            stamp = [(n, (folder / n).stat().st_size, int((folder / n).stat().st_mtime)) for n in names]
            key = hashlib.sha1(json.dumps([stamp, w, h, slide, xf, "420"]).encode()).hexdigest()[:16]
            SLIDES.mkdir(parents=True, exist_ok=True)
            out = SLIDES / f"{key}.mp4"
            if not out.exists():
                wide = w > 1920 or h > 1088                    # beyond Pi 4 H.264 hardware: use HEVC
                codec = (["-c:v", "libx265", "-preset", "ultrafast", "-crf", "22", "-x265-params", "log-level=error"]
                         if wide else ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-crf", "20"])
                total, blend = round(slide * fps), round(xf * fps)

                def chain(i, count, tag):
                    return (f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
                            f"loop=loop={count}:size=1:start=0,setpts=N/{fps}/TB,fps={fps}[{tag}]")

                with tempfile.TemporaryDirectory(dir=SLIDES) as tmp:
                    parts = []
                    for i, n in enumerate(names):
                        if gen != _usb_gen:
                            return
                        ov["progress"] = f"Preparing crossfade slideshow {i + 1}/{len(names)}"
                        part = Path(tmp) / f"{i:04d}.ts"
                        graph = (chain(0, total, "a") + ";" + chain(1, blend + 1, "b") +
                                 f";[a][b]xfade=transition=fade:duration={xf}:offset={slide - xf}")
                        subprocess.run(["nice", "-n", "10", "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                                        "-i", str(folder / n), "-i", str(folder / names[(i + 1) % len(names)]),
                                        "-filter_complex", graph, "-frames:v", str(total), "-r", str(fps),
                                        "-pix_fmt", "yuv420p", *codec, "-an", str(part)], check=True)
                        parts.append(part)
                    listing = Path(tmp) / "list.txt"
                    listing.write_text("".join(f"file '{p}'\n" for p in parts))
                    done = Path(tmp) / "show.mp4"
                    subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                                    "-i", str(listing), "-c", "copy", *(["-tag:v", "hvc1"] if wide else []),
                                    str(done)], check=True)
                    done.replace(out)
                for old in sorted(SLIDES.glob("*.mp4"), key=lambda p: p.stat().st_mtime)[:-5]:
                    old.unlink()
            if gen == _usb_gen:
                ov.update(show=str(out), slide=slide, names=list(names))
                ov.pop("pending", None)
                with_fade(lambda: load_playlist(0))
    except Exception as e:
        print("slideshow:", e, file=sys.stderr)
    finally:
        if gen == _usb_gen:
            ov.pop("progress", None)
            if ov.pop("pending", None):                       # render failed: plain slideshow
                apply_mode()


_boot_drives = set()          # drives already handled at start-up, so the watcher does not switch a second time


def wait_for_usb(timeout=6):
    """Early in the boot a plugged-in drive may not be mounted yet: wait a little so it is the first thing that plays."""
    def disk_present():
        return any(Path(p).exists() for p in ("/sys/block/sda", "/sys/block/sdb"))
    end = time.time() + timeout
    while disk_present() and not usb_drives() and time.time() < end:
        time.sleep(0.5)


def boot_guard():
    """Very early in the boot the screen may not be ready for mpv yet (it then sits idle without a picture).
    For the first minute make sure the autostart really happened: give mpv a new start and load the playlist again."""
    end, announced = time.time() + 60, False
    while time.time() < end:
        time.sleep(3)
        try:
            if not cfg["autoplay"] or not display_connected() or not files():
                continue
            if mpv.get("path") is not None:
                return                                        # something is playing: all good
            if not announced:
                print("boot guard: nothing is playing yet, starting again", file=sys.stderr)
                announced = True
            if not mpv.get("osd-width"):
                mpv.restart()
            load_playlist(0)
        except Exception as e:
            print("boot guard:", e, file=sys.stderr)


def usb_watcher():
    """Play a USB drive when it appears; return to the previous group when it is pulled."""
    known, last = set(_boot_drives), cfg.get("group", "")
    while True:
        time.sleep(2)
        try:
            now = set(usb_drives())
            added, removed = now - known, known - now
            known = now
            if cfg["usb_autoplay"]:
                new = [g for d in sorted(added) for g in usb_groups(d)]
                if new:
                    if not is_usb(last):
                        cfg["prev_group"] = last
                    with_fade(lambda: switch_group(new[0]))
                elif is_usb(last) and last[4:].split("/")[0] in removed:
                    back = cfg["prev_group"]
                    switch_group(back if back in groups() else groups()[0])
            last = cfg.get("group", "")
        except Exception as e:
            print("usb watcher:", e, file=sys.stderr)


def player_status(path):
    """What the screen and the decoder are really doing right now."""
    info = {"width": mpv.get("osd-width"), "height": mpv.get("osd-height"), "refresh": mpv.get("display-fps"),
            "video": None, "temp": None}
    if path:
        codec = (mpv.get("video-codec") or "").split(" /")[0].split(" (")[0]
        hw = mpv.get("hwdec-current")
        info["video"] = {"codec": codec, "width": mpv.get("width"), "height": mpv.get("height"),
                         "still": Path(path).suffix.lower() in IMAGE_EXTS, "fps": mpv.get("container-fps"),
                         "hardware": bool(hw) and hw != "no",
                         "dropped": (mpv.get("frame-drop-count") or 0) + (mpv.get("decoder-frame-drop-count") or 0)}
    try:
        info["temp"] = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except (OSError, ValueError):
        pass
    return info


WIFI_HELPER = "/usr/local/bin/looper-wifi"


def wifi_helper(*args, stdin=None):
    """Runs the root helper installed by ap-setup.sh (allowed through sudoers)."""
    try:
        r = subprocess.run(["sudo", "-n", WIFI_HELPER, *args], input=stdin, capture_output=True, text=True, timeout=40)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stdout + r.stderr).strip()


_ifaces = {"at": 0, "data": []}


def net_interfaces():
    """Ethernet / Wi-Fi interfaces with their address, gateway, DNS and DHCP-or-manual setting (cached for 5 s)."""
    if time.time() - _ifaces["at"] < 5:
        return _ifaces["data"]
    out = []
    try:
        text = subprocess.run(["nmcli", "-t", "-f", "GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,GENERAL.CONNECTION,"
                               "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS", "device", "show"],
                              capture_output=True, text=True, timeout=5).stdout
        for block in text.split("\n\n"):
            d = {}
            for line in block.splitlines():
                key, _, value = line.partition(":")
                d.setdefault(re.sub(r"\[\d+\]$", "", key), []).append(value)
            kind = (d.get("GENERAL.TYPE") or [""])[0]
            if kind not in ("ethernet", "wifi") or not (d.get("GENERAL.STATE") or [""])[0].startswith("100"):
                continue
            conn = (d.get("GENERAL.CONNECTION") or [""])[0]
            method = subprocess.run(["nmcli", "-g", "ipv4.method", "connection", "show", conn],
                                    capture_output=True, text=True, timeout=5).stdout.strip()
            out.append({"dev": d["GENERAL.DEVICE"][0], "type": kind, "ap": conn == "looper-ap", "conn": conn,
                        "address": (d.get("IP4.ADDRESS") or [""])[0], "gateway": (d.get("IP4.GATEWAY") or [""])[0],
                        "dns": d.get("IP4.DNS") or [], "method": "manual" if method == "manual" else "auto"})
    except (OSError, subprocess.SubprocessError, KeyError):
        pass
    _ifaces.update(at=time.time(), data=out)
    return out


def network_status():
    """Written by the looper-ap service: is the Pi on a Wi-Fi network or running its own access point?"""
    info = {}
    try:
        for line in Path("/run/looper-ap.state").read_text().splitlines():
            key, _, value = line.partition("=")
            info[key] = value
    except OSError:
        pass
    try:
        addresses = lan_addresses()
    except Exception:
        addresses = []
    return {"mode": info.get("mode"), "wanted": info.get("wanted"), "ssid": info.get("ssid"),
            "addresses": addresses, "interfaces": net_interfaces(), "host": socket.gethostname().split(".")[0],
            "managed": Path(WIFI_HELPER).exists()}


def status():
    names = files()
    path = mpv.get("path")
    cur = os.path.basename(path) if path else None
    show = bool(path) and path == showing()
    return {
        "trim": trim_of(cur) if cur and not show else None,
        "slideshow": show,
        "image_duration": cfg["image_duration"],
        "crossfade": cfg["usb_crossfade"],
        "preparing": ov.get("progress"),
        "files": names,
        "groups": groups(),
        "group": cfg.get("group", ""),
        "fade": cfg["fade"],
        "converting": list(_busy),
        "display": display_connected(),
        "current": ov["names"][show_slot()] if show else cur,
        "playing": bool(path) and not mpv.get("pause"),
        "paused": bool(mpv.get("pause")),
        "position": mpv.get("time-pos"),
        "duration": mpv.get("duration"),
        "volume": cfg["volume"],
        "mode": effective_mode(),
        "rotate": cfg["rotate"],
        "scaling": cfg["scaling"],
        "direct": cfg["direct"],
        "boot_group": cfg["boot_group"],
        "resolution": effective_res(),
        "saved_resolution": cfg["resolution"],
        "usb_match": cfg["usb_match_resolution"],
        "player": player_status(path),
        "network": network_status(),
    }


def do(action, arg=None):
    """Single entry point for web and OSC."""
    if action == "play" and showing() and arg not in (None, "") and mpv.get("path") == showing():
        names = ov["names"]
        if str(arg).lstrip("-").isdigit():
            seek_slot(int(arg))
        elif str(arg) in names:
            seek_slot(names.index(str(arg)))
    elif action == "play":
        if arg is None or arg == "":
            if mpv.get("path") is None:
                load_playlist(0)
            else:
                mpv.set("pause", False)
        elif isinstance(arg, int) or str(arg).lstrip("-").isdigit():
            names = files()
            i = int(arg)
            if 0 <= i < len(names):
                with_fade(lambda: play_name(names[i]))
        else:
            with_fade(lambda: play_name(str(arg)))
    elif action == "group":
        gl = groups()
        if str(arg) == "usb":
            name = next((g for g in gl if is_usb(g)), None)
        elif isinstance(arg, int) or str(arg).lstrip("-").isdigit():
            i = int(arg)
            name = gl[i] if 0 <= i < len(gl) else None
        else:
            name = str(arg) if str(arg) in gl else ("" if str(arg) == "root" and "" in gl else None)
        if name is not None:
            with_fade(lambda: switch_group(name))
    elif action == "newgroup":
        name = os.path.basename(str(arg or "")).strip()
        if name and not name.startswith("."):
            (MEDIA / name).mkdir(exist_ok=True)
    elif action == "grouporder":
        have = [g for g in groups() if not is_usb(g)]
        if isinstance(arg, list):
            wanted = [n for n in dict.fromkeys(arg) if n in have]
            cfg["group_order"] = wanted + [n for n in have if n not in wanted]
            save_config()
    elif action == "renamegroup" and isinstance(arg, dict):
        old, new = str(arg.get("from", "")), os.path.basename(str(arg.get("to", ""))).strip()
        if old and old in groups() and not is_usb(old) and new and new != old and not new.startswith(".") \
                and not (MEDIA / new).exists():
            (MEDIA / old).rename(MEDIA / new)
            if old in cfg["order"]:
                cfg["order"][new] = cfg["order"].pop(old)
            cfg["trim"] = {(new + k[len(old):] if k.startswith(old + "/") else k): v for k, v in cfg["trim"].items()}
            cfg["group_order"] = [new if n == old else n for n in cfg.get("group_order", [])]
            active = cfg.get("group") == old
            if active:
                cfg["group"] = new
            save_config()
            if active:
                with_fade(lambda: switch_group(new))
    elif action == "delgroup":
        name = os.path.basename(str((arg.get("name") if isinstance(arg, dict) else arg) or ""))
        everything = isinstance(arg, dict) and bool(arg.get("files"))
        d = MEDIA / name
        if name and not name.startswith(".") and d.is_dir():
            if everything or not any(d.iterdir()):
                if cfg.get("group") == name:                  # leave the group before its files disappear
                    others = [g for g in groups() if g != name and not is_usb(g)]
                    switch_group(others[0] if others else "")
                shutil.rmtree(d, ignore_errors=True)
                cfg["order"].pop(name, None)
                cfg["trim"] = {k: v for k, v in cfg["trim"].items() if not k.startswith(name + "/")}
                cfg["group_order"] = [n for n in cfg.get("group_order", []) if n != name]
                save_config()
    elif action == "fade":
        cfg["fade"] = max(0.0, min(5.0, float(arg)))
        save_config()
    elif action == "pause":
        mpv.set("pause", True if arg is None else bool(int(arg)))
    elif action == "toggle":
        if mpv.get("path") is None:                           # after Stop
            load_playlist(0)
        else:
            mpv.set("pause", not mpv.get("pause"))
    elif action == "stop":
        mpv.cmd("stop")
    elif action in ("next", "prev") and showing():
        seek_slot(show_slot() + (1 if action == "next" else -1))
    elif action in ("trim", "in", "out"):
        path, dur = mpv.get("path"), mpv.get("duration")
        if path and dur and not showing() and Path(path).suffix.lower() not in IMAGE_EXTS:
            name = os.path.basename(path)
            t = trim_of(name) or [0.0, dur]
            if action == "in":
                t = [float(arg), t[1]]
            elif action == "out":
                t = [t[0], float(arg)]
            else:
                t = [float(arg[0]), float(arg[1])] if isinstance(arg, list) else [0.0, dur]
            a, b = max(0.0, min(t[0], dur - 0.2)), min(dur, t[1])
            b = max(b, a + 0.2)
            key = f"{cfg.get('group', '')}/{name}"
            if a <= 0.05 and b >= dur - 0.05:
                cfg["trim"].pop(key, None)
            else:
                cfg["trim"][key] = [round(a, 3), round(b, 3)]
            save_config()
            play_name(name)                                   # restart this file with the new limits
    elif action == "next":
        with_fade(lambda: mpv.cmd("playlist-next", "force"))
    elif action == "prev":
        with_fade(lambda: mpv.cmd("playlist-prev", "force"))
    elif action == "restart":
        mpv.cmd("seek", 0, "absolute")
    elif action == "seek":
        mpv.cmd("seek", float(arg), "absolute")
    elif action == "volume":
        v = max(0, min(130, int(float(arg))))
        cfg["volume"] = v
        mpv.set("volume", v)
        save_config()
    elif action == "mode":
        ov.pop("force_all", None)
        cfg["mode"] = "one" if str(arg) in ("one", "1") else "all"
        apply_mode()
        save_config()
    elif action == "rotate":
        # no argument = next 90 degree step; otherwise an absolute angle
        deg = (int(cfg["rotate"]) + 90) if arg in (None, "") else int(float(arg))
        cfg["rotate"] = (round(deg / 90) * 90) % 360
        mpv.set("video-rotate", cfg["rotate"])
        apply_scaling()
        save_config()
        rebuild_slideshow()
    elif action == "order":
        have = files()
        if isinstance(arg, list):
            cfg["order"][cfg.get("group", "")] = [n for n in dict.fromkeys(arg) if n in have]
            save_config()
            refresh_queue()
            rebuild_slideshow()
    elif action == "bootgroup":
        cfg["boot_group"] = "last" if str(arg) == "last" else "first"
        save_config()
    elif action == "direct":
        on = str(arg).lower() in ("1", "true", "on", "1.0")
        if on != cfg["direct"]:
            cfg["direct"] = on
            save_config()
            mpv.restart()
            load_playlist(0)
    elif action in ("imagetime", "crossfade"):
        if action == "imagetime":
            cfg["image_duration"] = round(max(1.0, min(3600.0, float(arg))), 1)
        else:
            cfg["usb_crossfade"] = round(max(0.0, min(5.0, float(arg))), 1)
        cfg["usb_crossfade"] = min(cfg["usb_crossfade"], round(cfg["image_duration"] - 0.5, 1))
        save_config()
        if not rebuild_slideshow():
            apply_mode()
    elif action == "scaling":
        if str(arg) in ("fit", "fill", "fillh", "fillv", "stretch", "native"):
            cfg["scaling"] = str(arg)
            apply_scaling()
            save_config()
    elif action == "usbres":
        cfg["usb_match_resolution"] = str(arg).lower() not in ("0", "false", "off")
        save_config()
        if is_usb(cfg.get("group", "")):
            switch_group(cfg["group"])                        # applies or drops the file's resolution
    elif action == "resolution":
        res = str(arg).strip().lower()
        if res == "auto" or RES_RE.match(res):
            ov.pop("resolution", None)
            cfg["resolution"] = res
            save_config()
            mpv.restart()
            load_playlist(0)
            rebuild_slideshow()
    elif action == "reload":
        load_playlist(0)
    push_feedback()


_fb_client = None


def push_feedback():
    global _fb_client
    fb = cfg.get("osc_feedback")
    if not fb:
        return
    if _fb_client is None:
        _fb_client = SimpleUDPClient(fb[0], int(fb[1]))
    s = status()
    _fb_client.send_message("/status/current", s["current"] or "")
    _fb_client.send_message("/status/playing", int(s["playing"]))
    _fb_client.send_message("/status/volume", s["volume"])
    _fb_client.send_message("/status/mode", s["mode"])


# ---------------- OSC ----------------
def osc_handler(address, *args):
    action = address.strip("/").split("/", 1)[0]
    arg = args[0] if args else None
    if action in ("play", "pause", "toggle", "stop", "next", "prev", "restart", "seek",
                  "volume", "mode", "rotate", "scaling", "resolution", "usbres", "direct", "imagetime", "crossfade", "trim", "in", "out", "group", "fade", "reload"):
        try:
            do(action, arg)
        except Exception as e:  # never let a bad OSC message kill the server
            print("OSC error:", address, args, e, file=sys.stderr)


def start_osc():
    d = Dispatcher()
    d.set_default_handler(osc_handler)
    srv = ThreadingOSCUDPServer(("0.0.0.0", int(cfg["osc_port"])), d)
    threading.Thread(target=srv.serve_forever, daemon=True).start()


# ---------------- mDNS / Bonjour ----------------
def lan_addresses():
    import ifaddr
    return sorted({ip.ip for a in ifaddr.get_adapters() for ip in a.ips
                   if ip.is_IPv4 and not ip.ip.startswith(("127.", "169.254."))})


def mdns_services(host, addresses):
    from zeroconf import ServiceInfo
    label = f"Kuma Media Looper ({host})"
    server = f"kumalooper-{host}.local."               # own name: never clashes with the system's <host>.local
    wanted = (("_kumamedialooper._tcp.local.", cfg["web_port"], {"path": "/", "osc": str(cfg["osc_port"])}),
              ("_http._tcp.local.", cfg["web_port"], {"path": "/"}),
              ("_osc._udp.local.", cfg["osc_port"], {}))
    return [ServiceInfo(kind, f"{label}.{kind}", port=int(port), properties=props, server=server,
                        parsed_addresses=addresses) for kind, port, props in wanted]


_mdns = {"zc": None}


def stop_mdns():
    zc, _mdns["zc"] = _mdns["zc"], None
    if zc:
        zc.close()                                    # also says goodbye, so browsers drop the entry


def mdns_watcher():
    """Announce the looper, and announce again whenever the network address changes."""
    try:
        from zeroconf import IPVersion, Zeroconf
    except ImportError:
        print("mDNS off: run  venv/bin/pip install -r requirements.txt", file=sys.stderr)
        return
    host = re.sub(r"[^A-Za-z0-9-]", "-", socket.gethostname().split(".")[0])[:30]
    announced = []
    while True:
        try:
            addresses = lan_addresses()
            if addresses != announced:
                stop_mdns()
                if addresses:
                    zc = _mdns["zc"] = Zeroconf(ip_version=IPVersion.V4Only)
                    for info in mdns_services(host, addresses):
                        zc.register_service(info, allow_name_change=True)
                    print(f"mDNS: http://kumalooper-{host}.local:{cfg['web_port']}  ({', '.join(addresses)})")
                announced = addresses
        except Exception as e:                        # network not ready yet: try again
            print("mDNS:", repr(e), file=sys.stderr)
            stop_mdns()
            announced = []
        time.sleep(15)


def on_terminate(*_):
    stop_mdns()
    sys.exit(0)


# ---------------- Web ----------------
app = Flask(__name__, static_folder=str(BASE / "static"))
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 ** 3


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/status")
def api_status():
    return jsonify(status())


@app.post("/api/<action>")
def api_action(action):
    data = request.get_json(silent=True) or {}
    do(action, data.get("arg"))
    return jsonify(status())


@app.get("/api/network/scan")
def api_wifi_scan():
    ok, out = wifi_helper("scan")
    nets = []
    for line in out.splitlines() if ok else []:
        ssid, _, rest = line.partition("\t")
        signal, _, kind = rest.partition("\t")
        nets.append({"ssid": ssid, "signal": int(signal) if signal.isdigit() else 0, "secured": kind != "open"})
    nets.sort(key=lambda n: -n["signal"])
    return jsonify({"ok": ok, "networks": nets, "error": None if ok else out})


@app.post("/api/network/join")
def api_wifi_join():
    """Switches the Pi from its access point to this Wi-Fi network (the access point returns if that fails)."""
    data = request.get_json(silent=True) or {}
    ssid, password = str(data.get("ssid", "")), str(data.get("password", ""))
    if not ssid or any(c in ssid + password for c in "\r\n"):
        return jsonify({"ok": False, "message": "Invalid network name or password."}), 400
    ok, out = wifi_helper("join", stdin=f"{ssid}\n{password}\n")
    return jsonify({"ok": ok, "message": out}), (200 if ok else 400)


_IPV4 = re.compile(r"^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$")


@app.post("/api/network/ip")
def api_ip():
    """DHCP or a fixed IPv4 address for the Ethernet or Wi-Fi connection."""
    data = request.get_json(silent=True) or {}
    iface, method = data.get("iface"), data.get("method")
    if iface not in ("eth", "wifi") or method not in ("auto", "manual"):
        return jsonify({"ok": False, "message": "Invalid request."}), 400
    args = ["ip", iface, method]
    if method == "manual":
        address, gateway = str(data.get("address", "")).strip(), str(data.get("gateway", "")).strip()
        dns = [x for x in re.split(r"[\s,]+", str(data.get("dns", "")).strip()) if x]
        ip, _, prefix = address.partition("/")
        if not (_IPV4.match(ip) and prefix.isdigit() and 8 <= int(prefix) <= 30):
            return jsonify({"ok": False, "message": "Address must look like 192.168.0.50/24."}), 400
        if gateway and not _IPV4.match(gateway):
            return jsonify({"ok": False, "message": "Invalid gateway."}), 400
        if len(dns) > 3 or not all(_IPV4.match(x) for x in dns):
            return jsonify({"ok": False, "message": "DNS: up to 3 IPv4 addresses."}), 400
        args += [address, gateway or "-", ",".join(dns) or "-"]
    ok, out = wifi_helper(*args)
    return jsonify({"ok": ok, "message": out}), (200 if ok else 400)


@app.post("/api/network/ap")
def api_wifi_ap():
    ok, out = wifi_helper("ap")
    return jsonify({"ok": ok, "message": out}), (200 if ok else 400)


@app.post("/api/system/reboot")
def api_reboot():
    ok, out = wifi_helper("reboot")
    if not ok and "not found" in out:
        out = "Reboot is not set up: run ap-setup.sh on the Pi."
    return jsonify({"ok": ok, "message": out}), (200 if ok else 400)


@app.get("/api/codecs")
def api_codecs():
    """Codec / decoder note for every file of the active group (cached, filled in as ffprobe answers)."""
    out = {}
    for n in files():
        if Path(n).suffix.lower() in AV_EXTS:
            label, level = decode_note(probe_detail(group_dir() / n))
            if label:
                out[n] = {"label": label, "level": level}
    return jsonify(out)


@app.get("/api/modes")
def api_modes():
    res = cfg["resolution"]
    return jsonify({"modes": drm_modes(), "resolution": res,
                    "available": res == "auto" or find_mode(res) is not None})


_thumb_lock = threading.Lock()


@app.get("/api/thumb/<path:name>")
def api_thumb(name):
    """Small JPEG preview of a file in the active group, cached in media/.thumbs."""
    src = group_dir() / os.path.basename(name)
    if not src.is_file():
        return "", 404
    cache = MEDIA / ".thumbs" / re.sub(r"[^\w.-]", "_", cfg.get("group") or "_root")
    out = cache / (src.name + ".jpg")
    with _thumb_lock:                       # one ffmpeg at a time, playback comes first
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            cache.mkdir(parents=True, exist_ok=True)
            seek = [] if src.suffix.lower() in IMAGE_EXTS else ["-ss", "1"]
            try:
                subprocess.run(["nice", "-n", "19", "ffmpeg", "-y", "-loglevel", "error", *seek, "-i", str(src),
                                "-frames:v", "1", "-vf", "scale=160:-2", str(out)], timeout=30)
            except Exception as e:
                print("thumbnail:", e, file=sys.stderr)
    if not out.exists():
        return "", 404
    return send_from_directory(cache, out.name, max_age=0)


@app.post("/api/upload")
def api_upload():
    if is_usb(cfg.get("group", "")):
        return "USB drives are read-only: pick a local group to upload", 400
    for f in request.files.getlist("file"):
        name = os.path.basename(f.filename)
        if Path(name).suffix.lower() in EXTS:
            tmp = INCOMING / name
            f.save(tmp)
            _busy.append(name)
            _jobs.put((tmp, group_dir(), name))
    return jsonify(status())


@app.delete("/api/file/<path:name>")
def api_delete(name):
    p = group_dir() / os.path.basename(name)
    if is_usb(cfg.get("group", "")):
        return "USB drives are read-only", 400
    if p.is_file():
        p.unlink()
        refresh_queue()
    return jsonify(status())


def bind_web():
    """Port 80 when the service is allowed to use it (LOOPER_WEB_PORT=80), else the configured port."""
    port = int(os.environ.get("LOOPER_WEB_PORT") or cfg["web_port"])
    try:
        server = make_server("0.0.0.0", port, app, threaded=True)
    except PermissionError:
        print(f"No permission for port {port}: using 8080 (sudo bash ap-setup.sh allows port 80)", file=sys.stderr)
        port = 8080
        server = make_server("0.0.0.0", port, app, threaded=True)
    cfg["web_port"] = port                            # used by mDNS and the log; only saved if a setting changes
    return server


def main():
    start_osc()
    server = bind_web()
    mpv.start()
    mpv.set("volume", cfg["volume"])
    boot_usb = []
    if cfg["autoplay"] and cfg["usb_autoplay"]:            # a drive plugged in at power-on is handled here, not by the watcher
        wait_for_usb()
        boot_usb = [g for d in usb_drives() for g in usb_groups(d)]
        if boot_usb:
            _boot_drives.update(usb_drives())
    threading.Thread(target=fade_watcher, daemon=True).start()
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=display_watcher, daemon=True).start()
    threading.Thread(target=scaling_watcher, daemon=True).start()
    threading.Thread(target=usb_watcher, daemon=True).start()
    if cfg["autoplay"]:
        threading.Thread(target=boot_guard, daemon=True).start()
    if cfg["mdns"]:
        signal.signal(signal.SIGTERM, on_terminate)
        threading.Thread(target=mdns_watcher, daemon=True).start()
    if cfg["autoplay"]:
        if cfg["boot_group"] != "last":                    # slot 1, whatever it holds (video or images)
            local = [g for g in groups() if not is_usb(g)]
            if local and cfg.get("group") != local[0]:
                cfg["group"] = local[0]
                save_config()
        if boot_usb:                                       # a drive was plugged in at power-on: it wins over slot 1
            cfg["prev_group"] = cfg.get("group", "")
            switch_group(boot_usb[0])
        else:
            load_playlist(0)
    print(f"Web UI: http://0.0.0.0:{cfg['web_port']}  OSC: udp/{cfg['osc_port']}")
    server.serve_forever()


if __name__ == "__main__":
    main()
