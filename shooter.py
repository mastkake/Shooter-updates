"""
Shooter — Video Downloader  —  Created by Happy Arora
=================================================
Download from YouTube (videos + Shorts), Instagram Reels, TikTok, Snapchat, Pinterest
and 1000+ other sites — many links at once.

Features
- Paste many links at once (one per line, or mixed text)
- Choose the save folder (remembered)
- VPN reminder pop-up when TikTok links are detected
- Original / raw quality (TikTok without watermark, YouTube up to 4K/8K)
- Automatic FFmpeg setup (fixes YouTube merge / "ffmpeg not found" errors)
- Premiere Pro compatible: every video saved as H.264 + AAC MP4 (no MKV / VP9 / AV1 / Opus)
- In-app updates: new versions install with one click, no reinstall
- Light & dark themes, per-video and overall progress bars
"""

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog

try:
    import customtkinter as ctk
    import yt_dlp
except ImportError as _e:
    import tkinter as _tk
    from tkinter import messagebox as _mb
    _tk.Tk().withdraw()
    _mb.showerror("Missing components", f"{_e}\n\nPlease run the setup first:\n"
                                        "Windows: setup_windows.bat\nMac/Linux: ./setup_mac_linux.sh")
    sys.exit(1)

APP_NAME = "Shooter"
AUTHOR = "Happy Arora"
VERSION = "2.15"
CONFIG_FILE = Path.home() / ".shooter.json"
OLD_CONFIG_FILE = Path.home() / ".multi_video_downloader.json"  # settings from v1 are carried over
NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # hide ffmpeg console windows on Windows
APP_DIR = Path(__file__).resolve().parent
ICON_FILE = APP_DIR / "shooter.ico"
RUNTIME_VERSION = 1  # bump only when a release needs a new installer (new Python / bundled tools)


def update_manifest_url():
    """Where Shooter looks for updates. Set it in update_url.txt next to shooter.py."""
    try:
        url = (APP_DIR / "update_url.txt").read_text(encoding="utf-8").strip()
        return "" if "YOUR-" in url else url
    except Exception:
        return ""


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:4]) or (0,)


def apply_icon(win):
    """Show the Shooter icon in the title bar and taskbar (Windows)."""
    if os.name == "nt" and ICON_FILE.exists():
        try:
            win.iconbitmap(str(ICON_FILE))
            win.after(250, lambda: win.iconbitmap(str(ICON_FILE)))  # CTk resets it once on start
        except Exception:
            pass

# ----------------------------------------------------------------------------
# Platform detection
# ----------------------------------------------------------------------------
PLATFORMS = [
    ("TikTok", re.compile(r"(tiktok\.com|vm\.tiktok|vt\.tiktok)", re.I)),
    ("YouTube Shorts", re.compile(r"youtube\.com/shorts/", re.I)),
    ("YouTube", re.compile(r"(youtube\.com|youtu\.be|music\.youtube)", re.I)),
    ("Instagram", re.compile(r"(instagram\.com|instagr\.am)", re.I)),
    ("Snapchat", re.compile(r"snapchat\.com", re.I)),
    ("Pinterest", re.compile(r"(pinterest\.|pin\.it)", re.I)),
    ("Facebook", re.compile(r"(facebook\.com|fb\.watch)", re.I)),
    ("X / Twitter", re.compile(r"(twitter\.com|x\.com)", re.I)),
]
URL_RE = re.compile(r"https?://[^\s,;\"'<>]+", re.I)


def detect_platform(url: str) -> str:
    for name, rx in PLATFORMS:
        if rx.search(url):
            return name
    return "Other"


def extract_links(text: str):
    seen, out = set(), []
    for u in URL_RE.findall(text):
        u = u.rstrip(").]")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


# ----------------------------------------------------------------------------
# FFmpeg + JS runtime setup (YouTube fixes)
# ----------------------------------------------------------------------------
def _exe(name):
    return name + ".exe" if os.name == "nt" else name


def ffmpeg_dirs():
    """Folders where Shooter keeps its own FFmpeg (bundled by the installer or downloaded once)."""
    dirs = [APP_DIR / "ffmpeg", APP_DIR.parent / "ffmpeg"]
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Shooter" / "ffmpeg")
    dirs.append(Path.home() / ".shooter" / "ffmpeg")
    return dirs


def ffmpeg_works(path):
    try:
        r = subprocess.run([path, "-hide_banner", "-version"], capture_output=True, timeout=30,
                           creationflags=NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def find_ffmpeg(log=None, progress=None):
    """Return (ffmpeg, ffprobe).
    Order: Shooter's own copy -> system PATH -> download from Shooter's update server (Windows)
    -> static-ffmpeg / imageio-ffmpeg fallbacks."""
    log = log or (lambda m: None)
    for d in ffmpeg_dirs():
        for sub in (d, d / "bin"):
            f, p = sub / _exe("ffmpeg"), sub / _exe("ffprobe")
            if f.exists() and p.exists() and ffmpeg_works(str(f)):
                return str(f), str(p)
    f, p = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if f and p and ffmpeg_works(f):
        return f, p
    if os.name == "nt":
        try:
            got = download_ffmpeg(log, progress)
            if got:
                return got
        except Exception as e:
            log(f"   ↳ FFmpeg download from update server failed: {e}")
    try:  # static-ffmpeg ships ffmpeg + ffprobe (downloaded once on first run)
        from static_ffmpeg import run
        return run.get_or_fetch_platform_executables_else_raise()
    except Exception as e:
        log(f"   ↳ static-ffmpeg failed: {e}")
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe(), None
    except Exception:
        return None, None


def download_ffmpeg(log, progress=None):
    """Download Shooter's FFmpeg package (listed in version.json), verify it and unpack it."""
    url = update_manifest_url()
    if not url:
        return None
    req = urllib.request.Request(url + ("&" if "?" in url else "?") + f"t={int(time.time())}",
                                 headers={"User-Agent": f"Shooter/{VERSION}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        man = json.loads(r.read().decode("utf-8"))
    pkg = (man.get("ffmpeg") or {}).get("win64")
    if not pkg:
        return None
    target = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Shooter" / "ffmpeg"
    target.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / "ffmpeg-download.zip"
    log(f"Downloading FFmpeg ({pkg.get('size', 0) / 1048576:.0f} MB, one time only)…")
    h = hashlib.sha256()
    req = urllib.request.Request(pkg["url"] + f"?v={int(time.time())}",
                                 headers={"User-Agent": f"Shooter/{VERSION}", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as fh:
        total = int(r.headers.get("Content-Length") or pkg.get("size") or 0)
        got = 0
        while True:
            chunk = r.read(512 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            h.update(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total)
    if h.hexdigest().lower() != str(pkg["sha256"]).lower():
        tmp.unlink(missing_ok=True)
        raise ValueError("FFmpeg download was corrupted (checksum mismatch)")
    import zipfile
    with zipfile.ZipFile(tmp) as z:
        for m in z.namelist():  # flat package: never write outside the target folder
            name = os.path.basename(m)
            if name:
                with z.open(m) as src, open(target / name, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    tmp.unlink(missing_ok=True)
    f, p = target / "ffmpeg.exe", target / "ffprobe.exe"
    if f.exists() and p.exists() and ffmpeg_works(str(f)):
        log("✓ FFmpeg installed.")
        return str(f), str(p)
    raise RuntimeError("FFmpeg was downloaded but does not start")


def find_js_runtime():
    """YouTube now needs a JS runtime (Deno/Node) or formats go missing / HTTP 403."""
    bindir = Path(sys.executable).parent
    for name in ("deno", "node"):
        cand = bindir / _exe(name)
        path = str(cand) if cand.exists() else shutil.which(name)
        if path:
            return name, path
    return None, None


# ----------------------------------------------------------------------------
# Quality presets
# ----------------------------------------------------------------------------
QUALITIES = [
    "Original / Raw (Best quality)",
    "1080p max",
    "720p max",
    "Audio only (MP3)",
]

H264 = "[vcodec^=avc1]"
AAC = "[acodec^=mp4a]"


def build_format(quality: str, platform: str, premiere: bool = False, safe: bool = False,
                 h264_first: bool = False, audio_lang: str = "") -> dict:
    """Always keep the video's ORIGINAL audio language first. YouTube auto-dubs many videos (e.g. Hindi);
    without this, a dubbed AAC track could win over the original English Opus track."""
    f = _build_format(quality, platform, premiere, safe, h264_first)
    f["format_sort"] = ["lang"] + [x for x in f.get("format_sort", []) if x != "lang"]
    if audio_lang and platform.startswith("YouTube"):
        want = f"ba[language^={audio_lang}]"
        # chosen language first; if the video has no such track, the normal (original-language) choice follows
        f["format"] = (f"{want}/" if quality.startswith("Audio") else f"bv*+{want}/") + f["format"]
    return f


def _build_format(quality: str, platform: str, premiere: bool = False, safe: bool = False,
                  h264_first: bool = False) -> dict:
    """premiere: prefer H.264/AAC at the same resolution.
    h264_first ('Original file' mode): H.264/AAC beats a higher resolution, because Premiere can't
    decode VP9/AV1 (imports as audio only) and this mode never converts."""
    no_wm = "[format_note!*=?atermark]" if platform == "TikTok" else ""
    if h264_first and not quality.startswith("Audio"):
        cap = "1080" if quality.startswith("1080") else "720" if quality.startswith("720") else None
        sort = ["vcodec:h264", "acodec:aac", f"res:{cap}" if cap else "res", "fps", "br", "size"]
        if platform == "Pinterest" or safe:
            sort.insert(2, "proto:https")
        return {"format": f"bv*{no_wm}+ba/b{no_wm}/bv*+ba/b", "merge_output_format": "mp4",
                "format_sort": sort}
    if (platform == "Pinterest" or safe) and not quality.startswith("Audio"):
        # Pinterest also offers a normal single-file MP4 (with sound) — far more reliable than its HLS pieces
        cap = "1080" if quality.startswith("1080") else "720" if quality.startswith("720") else None
        sort = ([f"res:{cap}"] if cap else ["res"]) + ["fps", "proto:https", "vcodec:h264", "acodec:aac", "br"]
        return {"format": "b[protocol^=http][vcodec!=none][acodec!=none]/b[protocol^=http]/bv*+ba/b",
                "merge_output_format": "mp4", "format_sort": sort}
    # In Premiere mode prefer H.264 + AAC at the same resolution, so most videos need no conversion at all
    pref = ["vcodec:h264", "acodec:aac"] if premiere else []
    if quality.startswith("Original"):
        return {"format": f"bv*{no_wm}+ba/b{no_wm}/bv*+ba/b",
                "merge_output_format": "mp4",
                "format_sort": ["res", "fps", *pref, "br", "size"]}
    for cap in ("1080", "720"):
        if quality.startswith(cap):
            # res:N uses the shorter side, so vertical Reels/Shorts/TikTok are capped correctly
            return {"format": f"bv*{no_wm}+ba/b{no_wm}/bv*+ba/b",
                    "merge_output_format": "mp4",
                    "format_sort": [f"res:{cap}", "fps", *pref, "br"]}
    # audio
    return {"format": "ba/b",
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]}


def probe_media(ffprobe, path):
    """Return dict: v, a (codecs), pf (pixel format), dur, w, h, fps."""
    info = {"v": None, "a": None, "pf": None, "dur": 0.0, "w": 0, "h": 0, "fps": 30.0, "vbr": 0, "abr": 0}
    if not ffprobe:
        return info
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                              "stream=codec_type,codec_name,pix_fmt,width,height,avg_frame_rate,bit_rate:format=duration,bit_rate,size",
                              "-of", "json", path],
                             capture_output=True, text=True, creationflags=NO_WINDOW, timeout=60).stdout
        j = json.loads(out)
        for st in j.get("streams", []):
            if st.get("codec_type") == "video" and not info["v"]:
                info.update(v=st.get("codec_name"), pf=st.get("pix_fmt"), w=int(st.get("width") or 0),
                            h=int(st.get("height") or 0), vbr=int(st.get("bit_rate") or 0))
                try:
                    n, d = (st.get("avg_frame_rate") or "30/1").split("/")
                    info["fps"] = float(n) / float(d) if float(d) else 30.0
                except Exception:
                    pass
            if st.get("codec_type") == "audio" and not info["a"]:
                info["a"] = st.get("codec_name")
                info["abr"] = int(st.get("bit_rate") or 0)
        fmt = j.get("format") or {}
        info["dur"] = float(fmt.get("duration") or 0)
        if not info["vbr"]:  # WebM/MKV often don't store a per-stream bitrate: use the file's average
            total = int(fmt.get("bit_rate") or 0)
            if not total and info["dur"] and fmt.get("size"):
                total = int(int(fmt["size"]) * 8 / info["dur"])
            info["vbr"] = max(0, total - (info["abr"] or 128000))
    except Exception:
        pass
    return info


# H.264 encoders, fastest first. Hardware ones are tested once on this PC and skipped if unavailable.
ENCODERS = [
    ("NVIDIA GPU", "h264_nvenc", lambda k: ["-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", f"{k}k",
                                             "-maxrate", f"{k}k", "-bufsize", f"{k * 2}k",
                                             "-profile:v", "high"]),
    ("GPU (Media Foundation)", "h264_mf", lambda k: ["-hw_encoding", "1", "-rate_control", "u_vbr",
                                                     "-b:v", f"{k}k", "-profile:v", "high"]),
]
CPU_ENCODER = ("CPU", "libx264", lambda k: ["-preset", "veryfast", "-crf", "20", "-maxrate", f"{k}k",
                                            "-bufsize", f"{k * 2}k", "-profile:v", "high"])
_ENCODER = None


def pick_encoder(ffmpeg):
    """Find the fastest H.264 encoder that really works on this PC (cached)."""
    global _ENCODER
    if _ENCODER is None:
        _ENCODER = CPU_ENCODER
        for enc in ENCODERS:
            try:
                r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                                    "-i", "color=c=black:s=640x360:r=30:d=0.5", "-c:v", enc[1],
                                    *enc[2](4000), "-pix_fmt", "yuv420p", "-f", "null", "-"],
                                   capture_output=True, timeout=30, creationflags=NO_WINDOW)
                if r.returncode == 0:
                    _ENCODER = enc
                    break
            except Exception:
                pass
    return _ENCODER


def target_bitrate(info):
    """Bitrate (kbit/s) for the H.264 copy. It follows the SOURCE video: re-encoding can't add quality,
    so a 2 Mbps Reel stays ~2.5 Mbps instead of ballooning to 10+ Mbps. A little headroom (x1.3) keeps
    quality when converting from VP9/AV1/HEVC (which are more efficient than H.264)."""
    px = max(info["w"] * info["h"], 640 * 360)
    fps = min(max(info["fps"], 24), 60)
    floor = px * fps * 0.035 / 1000      # ~2.2 Mbps for 1080p30, ~1 Mbps for 720p30
    ceiling = px * fps * 0.20 / 1000     # ~12 Mbps for 1080p30 (only for very high-bitrate sources)
    src = info.get("vbr") or 0
    kbps = src * 1.3 / 1000 if src else px * fps * 0.08 / 1000
    return int(min(max(kbps, floor), ceiling))


def _run_ffmpeg(cmd, dur, progress):
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                creationflags=NO_WINDOW)
        for line in proc.stdout:
            if progress and dur and line.startswith("out_time_us="):
                try:
                    progress(min(1.0, int(line.split("=", 1)[1]) / 1e6 / dur))
                except ValueError:
                    pass
        err = proc.stderr.read()
        proc.wait()
        return proc.returncode == 0, err
    except Exception as e:
        return False, str(e)


PREMIERE_OK_PIX = (None, "yuv420p", "yuvj420p")  # 8-bit 4:2:0 — what Premiere imports reliably


def make_editor_friendly(ffmpeg, ffprobe, path, log, progress=None):
    """Make the file import cleanly into Premiere Pro / Vegas / DaVinci / CapCut:
    H.264 (8-bit 4:2:0) video + AAC audio in an MP4 container.
    Uses the GPU when possible; files that are already fine are only re-wrapped (seconds)."""
    info = probe_media(ffprobe, path)
    v, a, pf, dur = info["v"], info["a"], info["pf"], info["dur"]
    if v is None and a is None:
        return path
    video_ok = v == "h264" and pf in PREMIERE_OK_PIX
    audio_ok = a in (None, "aac")
    if video_ok and audio_ok and path.lower().endswith(".mp4"):
        return path
    out = os.path.splitext(path)[0] + ".premiere.tmp.mp4"
    aargs = ["-c:a", "copy"] if audio_ok else ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    base = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:v:0?", "-map", "0:a:0?"]
    tail = [*aargs, "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", out]
    if video_ok or v is None:
        log("   ↳ Premiere fix: re-wrapping to MP4 (no re-encode)" if video_ok else "   ↳ Premiere fix: audio")
        ok, err = _run_ffmpeg(base + (["-c:v", "copy"] if video_ok else []) + tail, dur, progress)
    else:
        encs = [pick_encoder(ffmpeg)]
        if encs[0] is not CPU_ENCODER:
            encs.append(CPU_ENCODER)  # if the GPU refuses this file, fall back to the CPU
        ok, err = False, ""
        br = target_bitrate(info)
        for name, codec, opts in encs:
            log(f"   ↳ Premiere fix: {v} / {a or '-'} → H.264 / AAC  ({name}, ~{br / 1000:.1f} Mbps "
                f"to match the source)")
            ok, err = _run_ffmpeg(base + ["-c:v", codec, *opts(br), "-pix_fmt", "yuv420p"] + tail, dur, progress)
            if ok:
                break
    if ok and os.path.exists(out) and os.path.getsize(out) > 0:
        final = os.path.splitext(path)[0] + ".mp4"
        os.remove(path)
        os.replace(out, final)
        return final
    if os.path.exists(out):
        os.remove(out)
    log("   ↳ Conversion failed, kept the original file. " + (err or "")[-200:])
    return path


def keep_original(ffmpeg, ffprobe, path, log):
    """'Original file' mode: never re-encode. Only re-wraps MKV/WebM into MP4 (stream copy, same size)
    when the streams fit in MP4. Returns (final path, short codec label, premiere_ready)."""
    info = probe_media(ffprobe, path)
    v, a, pf = info["v"], info["a"], info["pf"]
    ready = (v in (None, "h264") and pf in PREMIERE_OK_PIX and a in (None, "aac"))
    if ffmpeg and v == "h264" and pf in PREMIERE_OK_PIX and a not in (None, "aac"):
        # video is fine — only the audio (e.g. YouTube's original-language Opus track) is changed to AAC,
        # the picture is copied untouched
        out = os.path.splitext(path)[0] + ".orig.tmp.mp4"
        ok, err = _run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:v:0",
                               "-map", "0:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                               "-movflags", "+faststart", out], 0, None)
        if ok and os.path.exists(out) and os.path.getsize(out) > 0:
            final = os.path.splitext(path)[0] + ".mp4"
            os.remove(path)
            os.replace(out, final)
            log(f"   ↳ Original video kept — only the {a} audio was changed to AAC for Premiere")
            return final, "H.264 + AAC", True
        if os.path.exists(out):
            os.remove(out)
    label = " + ".join(x.upper().replace("H264", "H.264") for x in (v, a) if x) or "unknown"
    if ffmpeg and not path.lower().endswith(".mp4") and v in (None, "h264", "hevc", "av1", "vp9") \
            and a in (None, "aac", "mp3", "opus", "alac", "flac"):
        out = os.path.splitext(path)[0] + ".orig.tmp.mp4"
        ok, err = _run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0",
                               "-c", "copy", "-movflags", "+faststart", out], 0, None)
        if ok and os.path.exists(out) and os.path.getsize(out) > 0:
            final = os.path.splitext(path)[0] + ".mp4"
            os.remove(path)
            os.replace(out, final)
            log("   ↳ Original kept — only re-wrapped into MP4 (no re-encode)")
            return final, label, ready
        if os.path.exists(out):
            os.remove(out)
    return path, label, ready


def tiktok_reachable(timeout=6) -> bool:
    """True when TikTok opens = VPN is ON (TikTok is blocked in India without one).
    HTTPS is used, so an ISP block page can't be mistaken for TikTok."""
    try:
        req = urllib.request.Request("https://www.tiktok.com/robots.txt", headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status < 500 and "tiktok" in r.geturl().lower()
    except urllib.error.HTTPError as e:
        return e.code < 500 and "tiktok" in (e.geturl() or "").lower()
    except Exception:
        return False


# ----------------------------------------------------------------------------
# Snapchat helper
# yt-dlp only understands links shaped exactly like snapchat.com/spotlight/<id>.
# Share links (snapchat.com/t/…), @user/spotlight/…, add/user/spotlight/… and public
# Story / profile links are not supported by it, so Shooter handles them itself.
# ----------------------------------------------------------------------------
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
SNAP_SPOT_RE = re.compile(r"snapchat\.com/(?:@[\w.\-]+/|add/[\w.\-]+/)?spotlight/(?P<id>[\w\-]+)", re.I)
SNAP_MEDIA_KEYS = ("mediaUrl", "contentUrl", "mediaStreamUrl", "videoUrl", "snapMediaUrl")


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.read().decode("utf-8", "replace")


def normalize_snapchat(url):
    """Expand share links and rewrite any Spotlight link to the form yt-dlp supports."""
    final = url
    if re.search(r"(snapchat\.com/t/|t\.snapchat\.com|snapchat\.com/s/)", url, re.I):
        try:
            final, _ = http_get(url)
        except Exception:
            pass
    m = SNAP_SPOT_RE.search(final)
    if m:
        return f"https://www.snapchat.com/spotlight/{m.group('id')}"
    return final


def snapchat_media(url):
    """Read the public page and return (title, [media urls]) for Spotlight / public Story / profile pages."""
    final, html = http_get(url)
    title = None
    mt = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', html)
    if mt:
        title = mt.group(1)
    found = []
    nd = re.search(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if nd:
        try:
            data = json.loads(nd.group(1))
        except Exception:
            data = None
        want = SNAP_SPOT_RE.search(final)
        want = want.group("id") if want else None

        def walk(node, ctx_match):
            if isinstance(node, dict):
                sid = node.get("storyId")
                if not isinstance(sid, dict) and isinstance(node.get("story"), dict):
                    sid = node["story"].get("storyId")  # metadata sits next to "story", not inside it
                here = ctx_match
                if isinstance(sid, dict) and want:
                    here = sid.get("value") == want
                for k, v in node.items():
                    if k in SNAP_MEDIA_KEYS and isinstance(v, str) and v.startswith("http"):
                        found.append((here, v))
                    else:
                        walk(v, here)
            elif isinstance(node, list):
                for v in node:
                    walk(v, ctx_match)

        if data is not None:
            walk(data, None)
        if want:  # a single Spotlight: keep the matching snap, not the "related" feed
            exact = [u for ok, u in found if ok]
            found = [(True, exact[0])] if exact else found[:1]
    urls = list(dict.fromkeys(u for _, u in found))
    if not urls:
        mv = re.search(r'<meta[^>]+property="og:video(?::secure_url)?"[^>]+content="([^"]+)"', html)
        if mv:
            urls = [mv.group(1).replace("&amp;", "&")]
    return title, urls


def download_file(url, dest_noext, progress=None, cancel=None):
    """Stream a file to disk. Picks the extension from the server's content type."""
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Referer": "https://www.snapchat.com/"})
    with urllib.request.urlopen(req, timeout=60) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        ext = "jpg" if "jpeg" in ctype else "png" if "png" in ctype else "webp" if "webp" in ctype else "mp4"
        total = int(r.headers.get("Content-Length") or 0)
        path = f"{dest_noext}.{ext}"
        got = 0
        with open(path + ".part", "wb") as f:
            while True:
                if cancel is not None and cancel.is_set():
                    raise yt_dlp.utils.DownloadCancelled("Stopped by user")
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
    os.replace(path + ".part", path)
    return path


def glob_escape(t):
    return re.sub(r"([*?\[])", r"[\1]", t)


def safe_name(text, n=70):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", text or "").strip(" .")
    return (text[:n].strip() or "snapchat")


# ----------------------------------------------------------------------------
# Look & feel
# ----------------------------------------------------------------------------
UI_FONT = "Segoe UI" if os.name == "nt" else ("SF Pro Display" if sys.platform == "darwin" else "Inter")
MONO_FONT = "Consolas" if os.name == "nt" else ("Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono")

BG = ("#F3F4F8", "#0F1015")
CARD = ("#FFFFFF", "#181A21")
CARD_2 = ("#F7F8FB", "#20232C")
BORDER = ("#E4E6EE", "#2A2D38")
TEXT = ("#111827", "#F3F4F6")
MUTED = ("#6B7280", "#9AA0AE")
ACCENT = ("#6D5DF6", "#7C6DFF")
ACCENT_HOVER = ("#5A4AE3", "#6A5AF0")
SUCCESS = ("#16A34A", "#22C55E")
DANGER = ("#DC2626", "#F05252")
WARN = ("#D97706", "#F5A524")
TRACK = ("#E6E7EF", "#2A2D38")

PLATFORM_COLORS = {
    "YouTube": "#FF0033", "YouTube Shorts": "#FF0033", "Instagram": "#E1306C", "TikTok": "#111111",
    "Snapchat": "#F7C600", "Pinterest": "#E60023", "Facebook": "#1877F2", "X / Twitter": "#14171A",
    "Other": "#64748B",
}


def F(size=13, weight="normal", mono=False):
    return ctk.CTkFont(family=MONO_FONT if mono else UI_FONT, size=size, weight=weight)


# Audio languages YouTube offers as dubbed tracks (code = start of yt-dlp's "language" field)
AUDIO_LANGS = {
    "Original (as uploaded)": "", "English": "en", "Hindi": "hi", "Bengali": "bn", "Tamil": "ta",
    "Telugu": "te", "Marathi": "mr", "Gujarati": "gu", "Kannada": "kn", "Malayalam": "ml", "Punjabi": "pa",
    "Urdu": "ur", "Spanish": "es", "Portuguese": "pt", "French": "fr", "German": "de", "Italian": "it",
    "Russian": "ru", "Arabic": "ar", "Turkish": "tr", "Indonesian": "id", "Japanese": "ja", "Korean": "ko",
    "Chinese": "zh", "Thai": "th", "Vietnamese": "vi", "Polish": "pl", "Dutch": "nl",
}
LANG_NAMES = {v: k for k, v in AUDIO_LANGS.items() if v}

OUTPUTS = {"Premiere-ready": "premiere", "Original file": "original"}
OUTPUT_LABELS = {v: k for k, v in OUTPUTS.items()}
OUTPUT_HINTS = {
    "premiere": "Always H.264 + AAC MP4. Videos in other formats (VP9, AV1, HEVC, MKV) are converted, "
                "so Premiere never shows a codec error.",
    "original": "Exact file from the site, same size, never converted. Shooter still picks the H.264 MP4 "
                "version whenever the site offers one.",
}


class Stalled(Exception):
    def __init__(self, seconds, stage):
        super().__init__(f"no response for {seconds}s")
        self.seconds, self.stage = seconds, stage


class StageLogger:
    """Receives yt-dlp's messages: turns them into a short live status and counts as 'activity'."""
    STAGES = [("sleeping", "Site asked to slow down — waiting"), ("challenge", "Solving YouTube challenge"),
              ("js ", "Solving YouTube challenge"), ("player", "Loading YouTube player"),
              ("client config", "Contacting YouTube"), ("api json", "Reading video details"),
              ("webpage", "Opening the video page"), ("m3u8", "Reading video formats"),
              ("manifest", "Reading video formats"), ("destination", "Starting download"),
              ("[merger]", "Merging video + audio"), ("cookies", "Reading login cookies")]

    def __init__(self, st):
        self.st = st

    def _see(self, msg):
        self.st["activity"] = time.time()
        low = str(msg).lower()
        for key, text in self.STAGES:
            if key in low:
                self.st["stage"] = text
                break

    def debug(self, msg):
        if not str(msg).startswith("[debug] "):
            self._see(msg)

    info = warning = debug

    def error(self, msg):
        self._see(msg)


class Card(ctk.CTkFrame):
    def __init__(self, master, **kw):
        kw.setdefault("fg_color", CARD)
        kw.setdefault("corner_radius", 14)
        kw.setdefault("border_width", 1)
        kw.setdefault("border_color", BORDER)
        super().__init__(master, **kw)


def badge(master, text, color):
    fg = "#111111" if color == "#F7C600" else "#FFFFFF"
    return ctk.CTkLabel(master, text=f" {text} ", fg_color=color, text_color=fg, corner_radius=6,
                        font=F(11, "bold"), height=22)


class Dialog(ctk.CTkToplevel):
    """Modern modal dialog. Returns the key of the clicked button (or None)."""

    def __init__(self, parent, title, icon, heading, message, buttons, accent=ACCENT, watch=None):
        super().__init__(parent)
        self.result = None
        self._closed = False
        self._hit = False
        self.title(title)
        self.configure(fg_color=CARD)
        self.resizable(False, False)
        self.transient(parent)
        ctk.CTkLabel(self, text=icon, font=F(40)).pack(pady=(24, 4))
        ctk.CTkLabel(self, text=heading, font=F(18, "bold"), text_color=TEXT).pack(padx=30)
        ctk.CTkLabel(self, text=message, font=F(13), text_color=MUTED, justify="center",
                     wraplength=440).pack(padx=30, pady=(8, 18))
        if watch:  # (check_fn, key, text): checks in the background and continues by itself
            self._watch_lbl = ctk.CTkLabel(self, text="◌  " + watch[2], font=F(12, "bold"), text_color=WARN)
            self._watch_lbl.pack(pady=(0, 14))
            threading.Thread(target=self._watch_loop, args=(watch[0],), daemon=True).start()
            self.after(400, lambda: self._watch_tick(watch[1], 0))
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(padx=24, pady=(0, 22), fill="x")
        for i, (key, label, primary) in enumerate(buttons):
            b = ctk.CTkButton(row, text=label, height=38, corner_radius=10, font=F(13, "bold" if primary else "normal"),
                              command=lambda k=key: self._done(k))
            if primary:
                b.configure(fg_color=accent, hover_color=ACCENT_HOVER)
            else:
                b.configure(fg_color=CARD_2, hover_color=BORDER, text_color=TEXT, border_width=1,
                            border_color=BORDER)
            b.pack(side="left", expand=True, fill="x", padx=5)
        self.protocol("WM_DELETE_WINDOW", lambda: self._done(None))
        self.update_idletasks()
        w, h = max(self.winfo_reqwidth(), 480), self.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
        self.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
        self.after(50, self._grab)
        apply_icon(self)

    def _grab(self):
        try:
            self.grab_set()
            self.focus_force()
        except Exception:
            pass

    def _watch_loop(self, check):
        while not self._closed:
            try:
                if check():
                    self._hit = True
                    return
            except Exception:
                pass
            time.sleep(2.5)

    def _watch_tick(self, key, n):
        if self._closed:
            return
        if self._hit:
            self._watch_lbl.configure(text="✓  Detected — continuing…", text_color=SUCCESS)
            self.after(700, lambda: self._done(key))
            return
        self._watch_lbl.configure(text=self._watch_lbl.cget("text")[:1].translate(
            str.maketrans("◌◔◑◕", "◔◑◕◌")) + self._watch_lbl.cget("text")[1:])
        self.after(400, lambda: self._watch_tick(key, n + 1))

    def _done(self, key):
        if self._closed:
            return
        self._closed = True
        self.result = key
        self.grab_release()
        self.destroy()

    @classmethod
    def ask(cls, parent, *a, **kw):
        d = cls(parent, *a, **kw)
        parent.wait_window(d)
        return d.result


class DownloadRow(ctk.CTkFrame):
    """One item in the download queue with its own progress bar."""

    def __init__(self, master, url, platform):
        super().__init__(master, fg_color=CARD_2, corner_radius=12, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(1, weight=1)
        self.pct = 0.0
        self.state = "queued"
        badge(self, platform, PLATFORM_COLORS.get(platform, "#64748B")).grid(row=0, column=0, padx=(12, 8),
                                                                              pady=(10, 2), sticky="w")
        self.title = ctk.CTkLabel(self, text=self._short(url, 70), font=F(13, "bold"), text_color=TEXT, anchor="w")
        self.title.grid(row=0, column=1, sticky="ew", pady=(10, 2))
        self.pct_lbl = ctk.CTkLabel(self, text="0%", font=F(14, "bold"), text_color=ACCENT, width=56, anchor="e")
        self.pct_lbl.grid(row=0, column=2, padx=(6, 14), pady=(10, 2))
        self.bar = ctk.CTkProgressBar(self, height=8, corner_radius=4, progress_color=ACCENT, fg_color=TRACK)
        self.bar.set(0)
        self.bar.grid(row=1, column=0, columnspan=3, sticky="ew", padx=12, pady=(4, 2))
        self.status = ctk.CTkLabel(self, text="Queued", font=F(12), text_color=MUTED, anchor="w")
        self.status.grid(row=2, column=0, columnspan=3, sticky="ew", padx=12, pady=(0, 8))

    @staticmethod
    def _short(t, n):
        return t if len(t) <= n else t[: n - 1] + "…"

    def set_busy(self, on):
        if on == getattr(self, "_busy", False):
            return
        self._busy = on
        if on:
            self.bar.configure(mode="indeterminate")
            self.bar.start()
        else:
            self.bar.stop()
            self.bar.configure(mode="determinate")
            self.bar.set(self.pct)

    def update_row(self, status=None, pct=None, title=None, state=None, busy=None):
        if busy is not None:
            self.set_busy(busy)
        if pct is not None or state in ("done", "warn", "error", "skipped"):
            self.set_busy(False)
        if title:
            self.title.configure(text=self._short(title, 70))
        if pct is not None:
            self.pct = max(0.0, min(1.0, pct))
            self.bar.set(self.pct)
            self.pct_lbl.configure(text=f"{self.pct * 100:.0f}%")
        if status is not None:
            self.status.configure(text=status)
        if state:
            self.state = state
            color = {"done": SUCCESS, "warn": WARN, "error": DANGER, "skipped": MUTED,
                     "processing": WARN}.get(state, ACCENT)
            self.bar.configure(progress_color=color)
            self.pct_lbl.configure(text_color=color)
            if state in ("done", "warn"):
                self.pct = 1.0
                self.bar.set(1)
                self.pct_lbl.configure(text="100%")
            elif state in ("error", "skipped"):
                self.pct_lbl.configure(text="✕" if state == "error" else "—")
                self.status.configure(text_color=DANGER if state == "error" else MUTED)
            if state not in ("error", "skipped"):
                self.status.configure(text_color=WARN if state == "warn" else MUTED)


# ----------------------------------------------------------------------------
# App
# ----------------------------------------------------------------------------
class App(ctk.CTk):
    def __init__(self):
        self.cfg = self.load_cfg()
        ctk.set_appearance_mode(self.cfg["theme"])
        super().__init__(fg_color=BG)
        self.title(f"{APP_NAME} — by {AUTHOR}")
        self.geometry("1180x800")
        self.minsize(1000, 680)
        self.q = queue.Queue()
        self.ffmpeg = self.ffprobe = None
        self.js_name = self.js_path = None
        self.running = False
        self.cancel_flag = threading.Event()
        self.tools_ready = threading.Event()
        self.bot_check_hit = False
        self.rows = {}
        self.total_jobs = 0
        self.build_ui()
        apply_icon(self)
        self.after(100, self.poll_queue)
        threading.Thread(target=self.setup_tools, daemon=True).start()
        self.after(4000, lambda: self.check_updates(silent=True))
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- config ----------
    @staticmethod
    def load_cfg():
        cfg = {"folder": str(Path.home() / "Downloads" / "Video Downloads"), "quality": QUALITIES[0],
               "subfolders": True, "cookies_browser": "None", "cookies_file": "", "parallel": 2, "theme": "Dark",
               "premiere": True, "output": "", "audio_lang": ""}
        for f in (CONFIG_FILE, OLD_CONFIG_FILE):
            try:
                cfg.update(json.loads(f.read_text(encoding="utf-8")))
                break
            except Exception:
                pass
        if cfg.get("output") not in ("premiere", "original"):
            cfg["output"] = "premiere" if cfg.get("premiere", True) else "original"
        if cfg["quality"] not in QUALITIES:
            if str(cfg["quality"]).startswith("Editor"):
                cfg["premiere"] = True
            cfg["quality"] = QUALITIES[0]
        return cfg

    def save_cfg(self):
        self.cfg.update(folder=self.folder_var.get(), quality=self.quality_var.get(), subfolders=self.sub_var.get(),
                        output=OUTPUTS[self.output_var.get()],
                        audio_lang=AUDIO_LANGS.get(self.lang_var.get(), ""),
                        cookies_browser=self.cookie_var.get(), cookies_file=self.cookie_file,
                        parallel=int(self.par_var.get()), theme=self.theme_var.get())
        try:
            CONFIG_FILE.write_text(json.dumps(self.cfg, indent=2), encoding="utf-8")
        except Exception:
            pass

    # ---------- layout ----------
    def build_ui(self):
        self.grid_columnconfigure(0, weight=0, minsize=430)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Header ---------------------------------------------------------------
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=22, pady=(18, 10))
        head.grid_columnconfigure(1, weight=1)
        logo_png = ICON_FILE.with_suffix(".png")
        try:
            from PIL import Image
            self._logo = ctk.CTkImage(Image.open(logo_png), size=(58, 58))
            ctk.CTkLabel(head, text="", image=self._logo).grid(row=0, column=0, rowspan=2, padx=(0, 14))
        except Exception:
            ctk.CTkLabel(head, text="⬇", width=48, height=48, corner_radius=14, fg_color=ACCENT,
                         text_color="#FFFFFF", font=F(24, "bold")).grid(row=0, column=0, rowspan=2, padx=(0, 14))
        ctk.CTkLabel(head, text=APP_NAME.upper(), font=F(24, "bold"), text_color=TEXT, anchor="w") \
            .grid(row=0, column=1, sticky="sw")
        ctk.CTkLabel(head, text="Video Downloader  ·  YouTube  ·  Shorts  ·  Instagram Reels  ·  TikTok  ·  Snapchat  ·  Pinterest",
                     font=F(12), text_color=MUTED, anchor="w").grid(row=1, column=1, sticky="nw")
        right = ctk.CTkFrame(head, fg_color="transparent")
        right.grid(row=0, column=2, rowspan=2, sticky="e")
        ctk.CTkLabel(right, text=f"  ✦ Created by {AUTHOR}  ", font=F(12, "bold"), corner_radius=999,
                     fg_color=("#ECE9FF", "#262046"), text_color=ACCENT, height=30).pack(side="left", padx=(0, 12))
        self.theme_var = ctk.StringVar(value=self.cfg["theme"])
        ctk.CTkSegmentedButton(right, values=["Light", "Dark", "System"], variable=self.theme_var,
                               command=self.set_theme, font=F(12), height=30, selected_color=ACCENT,
                               selected_hover_color=ACCENT_HOVER, unselected_color=CARD_2,
                               unselected_hover_color=BORDER, text_color=TEXT).pack(side="left")

        # Left column ------------------------------------------------------------
        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(22, 10), pady=(0, 8))
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)

        lc = Card(left)
        lc.grid(row=0, column=0, sticky="nsew")
        lc.grid_columnconfigure(0, weight=1)
        lc.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(lc, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        ctk.CTkLabel(top, text="Video links", font=F(15, "bold"), text_color=TEXT).pack(side="left")
        self.count_lbl = ctk.CTkLabel(top, text="0 links", font=F(12), text_color=MUTED)
        self.count_lbl.pack(side="right")
        self.links = ctk.CTkTextbox(lc, font=F(12, mono=True), corner_radius=10, border_width=1,
                                    border_color=BORDER, fg_color=CARD_2, text_color=TEXT, wrap="none")
        self.links.grid(row=1, column=0, sticky="nsew", padx=16)
        self.links.bind("<KeyRelease>", lambda e: self.update_count())
        self.links.bind("<<Paste>>", lambda e: self.after(50, self.update_count))
        ctk.CTkLabel(lc, text="Paste links one per line — or any text with links in it.", font=F(11),
                     text_color=MUTED, anchor="w").grid(row=2, column=0, sticky="ew", padx=18, pady=(4, 0))
        self.chips = ctk.CTkFrame(lc, fg_color="transparent", height=26)
        self.chips.grid(row=3, column=0, sticky="ew", padx=16, pady=(4, 2))
        bt = ctk.CTkFrame(lc, fg_color="transparent")
        bt.grid(row=4, column=0, sticky="ew", padx=16, pady=(6, 14))
        self._ghost(bt, "Paste", self.paste).pack(side="left", expand=True, fill="x", padx=(0, 6))
        self._ghost(bt, "Clear", self.clear_links).pack(side="left", expand=True, fill="x")

        # Settings card
        sc = Card(left)
        sc.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        sc.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(sc, text="Settings", font=F(15, "bold"), text_color=TEXT, anchor="w") \
            .grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 4))

        self._label(sc, "Save location").grid(row=1, column=0, sticky="w", padx=16)
        fr = ctk.CTkFrame(sc, fg_color="transparent")
        fr.grid(row=2, column=0, sticky="ew", padx=16, pady=(2, 8))
        fr.grid_columnconfigure(0, weight=1)
        self.folder_var = ctk.StringVar(value=self.cfg["folder"])
        ctk.CTkEntry(fr, textvariable=self.folder_var, height=34, corner_radius=8, border_color=BORDER,
                     fg_color=CARD_2, text_color=TEXT, font=F(12)).grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(fr, text="Browse", width=78, height=34, corner_radius=8, fg_color=ACCENT,
                      hover_color=ACCENT_HOVER, font=F(12, "bold"), command=self.pick_folder) \
            .grid(row=0, column=1, padx=(6, 0))
        self._ghost(fr, "Open", self.open_folder, width=60, height=34).grid(row=0, column=2, padx=(6, 0))

        g = ctk.CTkFrame(sc, fg_color="transparent")
        g.grid(row=3, column=0, sticky="ew", padx=16)
        g.grid_columnconfigure((0, 1), weight=1, uniform="s")
        self._label(g, "Quality").grid(row=0, column=0, sticky="w")
        self._label(g, "Simultaneous downloads").grid(row=0, column=1, sticky="w", padx=(10, 0))
        self.quality_var = ctk.StringVar(value=self.cfg["quality"])
        self._menu(g, self.quality_var, QUALITIES).grid(row=1, column=0, sticky="ew", pady=(2, 8))
        self.par_var = ctk.StringVar(value=str(self.cfg["parallel"]))
        ctk.CTkSegmentedButton(g, values=["1", "2", "3", "4", "5"], variable=self.par_var, height=32, font=F(12),
                               selected_color=ACCENT, selected_hover_color=ACCENT_HOVER, unselected_color=CARD_2,
                               unselected_hover_color=BORDER, text_color=TEXT) \
            .grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=(2, 8))

        self._label(g, "Login cookies (Instagram / private)").grid(row=2, column=0, sticky="w")
        self.cookie_var = ctk.StringVar(value=self.cfg["cookies_browser"])
        self._menu(g, self.cookie_var, ["None", "Firefox", "Chrome", "Edge", "Brave", "Opera", "Vivaldi"],
                   command=self.on_cookie_browser) \
            .grid(row=3, column=0, sticky="ew", pady=(2, 8))
        self.cookie_file = self.cfg.get("cookies_file", "")
        self.cookie_btn = self._ghost(g, self._cookie_text(), self.pick_cookie_file, height=32)
        self.cookie_btn.grid(row=3, column=1, sticky="ew", padx=(10, 0), pady=(2, 8))

        self._label(g, "Audio language (YouTube)").grid(row=4, column=0, sticky="w")
        self.lang_var = ctk.StringVar(value=LANG_NAMES.get(self.cfg.get("audio_lang", ""), "Original (as uploaded)"))
        self._menu(g, self.lang_var, list(AUDIO_LANGS)).grid(row=5, column=0, sticky="ew", pady=(2, 8))
        ctk.CTkLabel(g, text="Uses YouTube's dubbed track in this language when the video has one. "
                             "Instagram, TikTok & Pinterest have only the original audio.",
                     font=F(10), text_color=MUTED, anchor="w", justify="left", wraplength=230) \
            .grid(row=4, column=1, rowspan=2, sticky="w", padx=(10, 0))

        outf = ctk.CTkFrame(sc, fg_color="transparent")
        outf.grid(row=4, column=0, sticky="ew", padx=16, pady=(4, 0))
        outf.grid_columnconfigure(1, weight=1)
        self._label(outf, "Output").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.output_var = ctk.StringVar(value=OUTPUT_LABELS[self.cfg.get("output", "premiere")])
        ctk.CTkSegmentedButton(outf, values=list(OUTPUTS), variable=self.output_var, height=32, font=F(12, "bold"),
                               selected_color=ACCENT, selected_hover_color=ACCENT_HOVER, unselected_color=CARD_2,
                               unselected_hover_color=BORDER, text_color=TEXT,
                               command=lambda v: (self.output_hint.configure(text=OUTPUT_HINTS[OUTPUTS[v]]),
                                                  self.save_cfg())) \
            .grid(row=0, column=1, sticky="ew")
        self.output_hint = ctk.CTkLabel(sc, text=OUTPUT_HINTS[self.cfg.get("output", "premiere")], font=F(11),
                                        text_color=MUTED, anchor="w", justify="left", wraplength=480)
        self.output_hint.grid(row=5, column=0, sticky="w", padx=16, pady=(4, 0))
        self.sub_var = ctk.BooleanVar(value=self.cfg["subfolders"])
        ctk.CTkSwitch(sc, text="Separate folder for each platform", variable=self.sub_var, font=F(12),
                      text_color=TEXT, progress_color=ACCENT).grid(row=6, column=0, sticky="w", padx=16, pady=(8, 14))

        # Right column -------------------------------------------------------------
        rc = Card(self)
        rc.grid(row=1, column=1, sticky="nsew", padx=(10, 22), pady=(0, 8))
        rc.grid_columnconfigure(0, weight=1)
        rc.grid_rowconfigure(2, weight=1)

        hdr = ctk.CTkFrame(rc, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 4))
        ctk.CTkLabel(hdr, text="Downloads", font=F(15, "bold"), text_color=TEXT).pack(side="left")
        self.stop_btn = ctk.CTkButton(hdr, text="Stop", width=80, height=38, corner_radius=10, font=F(13, "bold"),
                                      fg_color="transparent", border_width=1, border_color=DANGER, text_color=DANGER,
                                      hover_color=("#FDECEC", "#3A1C1F"), command=self.stop, state="disabled")
        self.stop_btn.pack(side="right")
        self.start_btn = ctk.CTkButton(hdr, text="⬇  Download All", width=170, height=38, corner_radius=10,
                                       font=F(14, "bold"), fg_color=ACCENT, hover_color=ACCENT_HOVER,
                                       command=self.start)
        self.start_btn.pack(side="right", padx=(0, 8))
        self.retry_btn = ctk.CTkButton(hdr, text="↻  Retry failed", width=130, height=38, corner_radius=10,
                                       font=F(13, "bold"), fg_color=("#FDF0DC", "#3A2A12"), text_color=WARN,
                                       hover_color=("#FAE3BE", "#4A3516"), command=self.retry_failed)
        self.jobs = {}

        ov = ctk.CTkFrame(rc, fg_color=CARD_2, corner_radius=12)
        ov.grid(row=1, column=0, sticky="ew", padx=16, pady=(8, 8))
        ov.grid_columnconfigure(0, weight=1)
        self.overall_lbl = ctk.CTkLabel(ov, text="Overall progress", font=F(12), text_color=MUTED, anchor="w")
        self.overall_lbl.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 0))
        self.overall_pct = ctk.CTkLabel(ov, text="0%", font=F(20, "bold"), text_color=ACCENT)
        self.overall_pct.grid(row=0, column=1, rowspan=2, padx=14)
        self.overall_bar = ctk.CTkProgressBar(ov, height=12, corner_radius=6, progress_color=ACCENT, fg_color=TRACK)
        self.overall_bar.set(0)
        self.overall_bar.grid(row=1, column=0, sticky="ew", padx=14, pady=(6, 12))

        self.list = ctk.CTkScrollableFrame(rc, fg_color="transparent", corner_radius=0)
        self.list.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 6))
        self.list.grid_columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(self.list, text="No downloads yet\n\nPaste your links on the left and press "
                                                  "“Download All”.", font=F(13), text_color=MUTED, justify="center")
        self.empty.grid(row=0, column=0, pady=80)

        lh = ctk.CTkFrame(rc, fg_color="transparent")
        lh.grid(row=3, column=0, sticky="ew", padx=16)
        ctk.CTkLabel(lh, text="Activity log", font=F(12, "bold"), text_color=MUTED).pack(side="left")
        self.logbox = ctk.CTkTextbox(rc, height=110, font=F(11, mono=True), corner_radius=10, fg_color=CARD_2,
                                     text_color=MUTED, border_width=1, border_color=BORDER, state="disabled")
        self.logbox.grid(row=4, column=0, sticky="ew", padx=16, pady=(4, 14))

        # Footer ------------------------------------------------------------------
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.grid(row=2, column=0, columnspan=2, sticky="ew", padx=24, pady=(0, 12))
        ctk.CTkLabel(foot, text=f"© {time.strftime('%Y')} Created by {AUTHOR}  ·  v{VERSION}", font=F(11),
                     text_color=MUTED).pack(side="left")
        self.update_btn = ctk.CTkButton(foot, text="⟳ Update engine", width=120, height=26, corner_radius=8,
                                        font=F(11), fg_color="transparent", text_color=MUTED, hover_color=BORDER,
                                        border_width=1, border_color=BORDER, command=self.update_ytdlp)
        self.update_btn.pack(side="right")
        self.check_btn = ctk.CTkButton(foot, text="Check for updates", width=130, height=26, corner_radius=8,
                                       font=F(11), fg_color="transparent", text_color=MUTED, hover_color=BORDER,
                                       border_width=1, border_color=BORDER,
                                       command=lambda: self.check_updates(silent=False))
        self.check_btn.pack(side="right", padx=(0, 8))
        self.tools_lbl = ctk.CTkLabel(foot, text="● Preparing tools…", font=F(11), text_color=WARN)
        self.tools_lbl.pack(side="right", padx=12)

    # small widget factories
    def _ghost(self, master, text, cmd, width=0, height=34):
        return ctk.CTkButton(master, text=text, command=cmd, width=width, height=height, corner_radius=8,
                             fg_color=CARD_2, hover_color=BORDER, text_color=TEXT, border_width=1,
                             border_color=BORDER, font=F(12))

    def _label(self, master, text):
        return ctk.CTkLabel(master, text=text, font=F(12), text_color=MUTED, anchor="w")

    def on_cookie_browser(self, choice):
        self.save_cfg()
        if os.name == "nt" and choice in ("Chrome", "Edge", "Brave", "Opera", "Vivaldi"):
            Dialog.ask(self, "Login cookies", "🍪", f"{choice} may not work on Windows",
                       f"{choice} locks its saved logins on Windows (app-bound encryption), so Shooter usually "
                       "can't read them.\n\nBest option: log in to YouTube / Instagram in Firefox and choose "
                       "Firefox here. Or export a cookies.txt file with a browser extension and use "
                       "“Use cookies.txt…”.", [("ok", "OK", True)])

    def _menu(self, master, var, values, command=None):
        return ctk.CTkOptionMenu(master, variable=var, values=values, height=32, corner_radius=8, font=F(12),
                                 command=command,
                                 fg_color=CARD_2, button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                                 text_color=TEXT, dropdown_font=F(12), dynamic_resizing=False)

    def _cookie_text(self):
        return f"📄 {os.path.basename(self.cookie_file)}" if self.cookie_file else "Use cookies.txt…"

    # ---------- small actions ----------
    def set_theme(self, mode):
        ctk.set_appearance_mode(mode)
        self.save_cfg()

    def log(self, msg):
        self.q.put(("log", msg))

    def ui(self, fn):
        """Run fn on the UI thread (Tk must not be touched from worker threads)."""
        self.q.put(("call", fn))

    def set_row(self, iid, **kw):
        self.q.put(("row", iid, kw))

    def update_count(self):
        links = extract_links(self.links.get("1.0", "end"))
        self.count_lbl.configure(text=f"{len(links)} link{'s' if len(links) != 1 else ''}")
        for w in self.chips.winfo_children():
            w.destroy()
        counts = {}
        for u in links:
            p = detect_platform(u)
            counts[p] = counts.get(p, 0) + 1
        for p, n in counts.items():
            badge(self.chips, f"{p} · {n}", PLATFORM_COLORS.get(p, "#64748B")).pack(side="left", padx=(0, 6))

    def paste(self):
        try:
            txt = self.clipboard_get().strip()
        except Exception:
            return
        cur = self.links.get("1.0", "end").strip()
        self.links.insert("end", ("\n" if cur else "") + txt + "\n")
        self.update_count()

    def clear_links(self):
        self.links.delete("1.0", "end")
        self.update_count()

    def pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.folder_var.get() or str(Path.home()),
                                    title="Choose download folder")
        if d:
            self.folder_var.set(d)
            self.save_cfg()

    def open_folder(self):
        d = self.folder_var.get()
        os.makedirs(d, exist_ok=True)
        if os.name == "nt":
            os.startfile(d)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])

    def pick_cookie_file(self):
        if self.cookie_file:
            self.cookie_file = ""
        else:
            self.cookie_file = filedialog.askopenfilename(title="Choose cookies.txt",
                                                          filetypes=[("Cookies", "*.txt"), ("All files", "*.*")]) or ""
        self.cookie_btn.configure(text=self._cookie_text())

    # ---------- queue pump (thread-safe UI updates) ----------
    def poll_queue(self):
        changed = False
        try:
            for _ in range(400):
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self.logbox.configure(state="normal")
                    self.logbox.insert("end", item[1] + "\n")
                    self.logbox.see("end")
                    self.logbox.configure(state="disabled")
                elif kind == "row":
                    row = self.rows.get(item[1])
                    if row:
                        row.update_row(**item[2])
                        changed = True
                elif kind == "tools":
                    self.tools_lbl.configure(text=item[1], text_color=item[2])
                elif kind == "call":
                    item[1]()
                elif kind == "done":
                    self.update_overall()
                    self.finish(item[1])
        except queue.Empty:
            pass
        if changed:
            self.update_overall()
        self.after(100, self.poll_queue)

    def update_overall(self):
        active = [r for r in self.rows.values() if r.state != "skipped"]
        if not active:
            return
        done = sum(1 for r in active if r.state in ("done", "warn"))
        failed = sum(1 for r in active if r.state == "error")
        pct = sum(1.0 if r.state in ("done", "warn", "error") else r.pct for r in active) / len(active)
        self.overall_bar.set(pct)
        self.overall_pct.configure(text=f"{pct * 100:.0f}%")
        txt = f"Overall progress  ·  {done} of {len(active)} completed"
        if failed:
            txt += f"  ·  {failed} failed"
        self.overall_lbl.configure(text=txt)

    # ---------- tools ----------
    def setup_tools(self):
        self.q.put(("tools", "● Preparing FFmpeg…", WARN))

        def ff_progress(f):
            self.q.put(("tools", f"● Downloading FFmpeg {f * 100:.0f}%  (one time only)", WARN))
        self.ffmpeg, self.ffprobe = find_ffmpeg(self.log, ff_progress)
        self.js_name, self.js_path = find_js_runtime()
        ok = bool(self.ffmpeg and self.js_name)
        enc = pick_encoder(self.ffmpeg)[0] if self.ffmpeg else None
        if enc:
            self.log(f"Video conversion will use: {enc}")
        parts = [(f"FFmpeg ✓ ({'GPU' if enc and enc != 'CPU' else 'CPU'})") if self.ffmpeg else "FFmpeg ✕",
                 f"{self.js_name.title()} ✓" if self.js_name else "Deno ✕",
                 f"yt-dlp {yt_dlp.version.__version__}"]
        self.q.put(("tools", "● " + "   ".join(parts), SUCCESS if ok else DANGER))
        if not self.ffmpeg:
            self.log("⚠ FFmpeg could not be set up — check your internet and restart Shooter "
                     "(needed to merge video + audio). Details are above.")
        if not self.js_name:
            self.log("⚠ Deno / Node not found — YouTube may fail. Fix: pip install deno (setup does this).")
        self.tools_ready.set()

    # ---------- app updates ----------
    def check_updates(self, silent=True):
        url = update_manifest_url()
        if not url:
            if not silent:
                Dialog.ask(self, "Updates", "ℹ️", "Updates not set up",
                           "This copy of Shooter has no update address yet (update_url.txt).",
                           [("ok", "OK", True)])
            return

        def work():
            try:
                req = urllib.request.Request(url + ("&" if "?" in url else "?") + f"t={int(time.time())}",
                                             headers={"User-Agent": f"Shooter/{VERSION}"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    man = json.loads(r.read().decode("utf-8"))
                self.ui(lambda: self.on_manifest(man, silent))
            except Exception as e:
                err = str(e)
                if not silent:
                    self.ui(lambda: Dialog.ask(self, "Updates", "⚠️", "Couldn't check for updates",
                                                     f"Please check your internet connection.\n\n{err}",
                                                     [("ok", "OK", True)]))
        threading.Thread(target=work, daemon=True).start()

    def on_manifest(self, man, silent):
        new = str(man.get("version", "0"))
        if vtuple(new) <= vtuple(VERSION):
            if not silent:
                Dialog.ask(self, "Updates", "✅", "You're up to date", f"Shooter {VERSION} is the latest version.",
                           [("ok", "OK", True)], accent=SUCCESS)
            return
        if silent and self.cfg.get("skip_version") == new:
            return
        notes = str(man.get("notes", "")).strip()[:600]
        if int(man.get("min_runtime", 1)) > RUNTIME_VERSION:  # big update: needs the new installer
            ans = Dialog.ask(self, "Update available", "🚀", f"Shooter {new} is available",
                             (notes + "\n\n" if notes else "") + "This update needs the new installer. "
                             "Your settings will be kept.", [("later", "Later", False),
                                                            ("get", "Download installer", True)])
            if ans == "get" and man.get("installer_url"):
                webbrowser.open(man["installer_url"])
            elif ans == "later":
                self.cfg["skip_version"] = new
                self.save_cfg()
            return
        if self.running:
            self.log(f"Update {new} is available — it will be offered after the current downloads.")
            self.after(30000, lambda: self.on_manifest(man, silent))
            return
        ans = Dialog.ask(self, "Update available", "🚀", f"Shooter {new} is available",
                         (notes + "\n\n" if notes else "") + f"You have {VERSION}. Update takes a few seconds "
                         "and Shooter restarts by itself.", [("later", "Later", False), ("now", "Update now", True)])
        if ans == "now":
            self.apply_update(man)
        elif ans == "later":
            self.cfg["skip_version"] = new
            self.save_cfg()

    def apply_update(self, man):
        self.check_btn.configure(state="disabled", text="Updating…")
        self.log(f"Downloading Shooter {man.get('version')}…")

        def work():
            staged = []
            try:
                for f in man.get("files", []):
                    name = os.path.basename(str(f["name"]))  # files only go into the app folder
                    if Path(name).suffix.lower() not in (".py", ".pyw", ".png", ".ico", ".json") or \
                            name.startswith("."):
                        continue  # only Shooter's own app files can be replaced
                    furl = f["url"] + ("&" if "?" in f["url"] else "?") + f"v={man.get('version')}-{int(time.time())}"
                    req = urllib.request.Request(furl, headers={"User-Agent": f"Shooter/{VERSION}",
                                                                "Cache-Control": "no-cache"})
                    with urllib.request.urlopen(req, timeout=60) as r:
                        data = r.read()
                    if hashlib.sha256(data).hexdigest().lower() != str(f["sha256"]).lower():
                        raise ValueError(f"{name}: download was corrupted (checksum mismatch)")
                    tmp = APP_DIR / (name + ".new")
                    tmp.write_bytes(data)
                    staged.append((tmp, APP_DIR / name))
                for tmp, dst in staged:  # keep a backup so a bad update can be rolled back
                    if dst.exists():
                        shutil.copy2(dst, dst.with_name(dst.name + ".bak"))
                    os.replace(tmp, dst)
                if man.get("update_engine"):
                    self.log("Updating download engine…")
                    subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"],
                                   capture_output=True, creationflags=NO_WINDOW)
                self.ui(self.restart_after_update)
            except Exception as e:
                for tmp, _ in staged:
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                self.log(f"✕ Update failed: {e}")
                self.ui(lambda: self.check_btn.configure(state="normal", text="Check for updates"))
        threading.Thread(target=work, daemon=True).start()

    def restart_after_update(self):
        Dialog.ask(self, "Updated", "✅", "Update installed", "Shooter will now restart.",
                   [("ok", "Restart", True)], accent=SUCCESS)
        self.save_cfg()
        launcher = APP_DIR / "launch.pyw"
        args = [sys.executable, str(launcher)] if launcher.exists() and os.name == "nt" else \
            [sys.executable, str(APP_DIR / "shooter.py")]
        try:
            subprocess.Popen(args, cwd=str(APP_DIR))
        finally:
            self.destroy()

    def update_ytdlp(self):
        if self.running:
            return
        self.update_btn.configure(state="disabled", text="Updating…")

        def run():
            self.log("Updating download engine (yt-dlp)…")
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]", "deno"],
                               capture_output=True, text=True, creationflags=NO_WINDOW)
            self.log("✓ Updated — please restart the app." if r.returncode == 0
                     else "✕ Update failed:\n" + r.stderr[-600:])
            self.ui(lambda: self.update_btn.configure(state="normal", text="⟳ Update engine"))
        threading.Thread(target=run, daemon=True).start()

    # ---------- download flow ----------
    def start(self):
        if self.running:
            return
        links = extract_links(self.links.get("1.0", "end"))
        if not links:
            Dialog.ask(self, "No links", "🔗", "No links found",
                       "Paste at least one video link (YouTube, Instagram, TikTok, Snapchat, Pinterest…).",
                       [("ok", "OK", True)])
            return
        folder = self.folder_var.get().strip()
        if not folder:
            self.pick_folder()
            folder = self.folder_var.get().strip()
            if not folder:
                return
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as e:
            Dialog.ask(self, "Folder error", "📁", "Can't use this folder", str(e), [("ok", "OK", True)])
            return
        self.save_cfg()

        jobs = [(u, detect_platform(u)) for u in links]
        for w in self.list.winfo_children():
            w.destroy()
        self.rows.clear()
        self.jobs = {}
        todo = []
        for i, (u, p) in enumerate(jobs):
            row = DownloadRow(self.list, u, p)
            row.grid(row=i, column=0, sticky="ew", padx=6, pady=5)
            self.rows[i] = row
            self.jobs[i] = (u, p)
            todo.append((i, u, p))
        self.launch(todo)

    def current_options(self):
        return dict(folder=self.folder_var.get().strip(), quality=self.quality_var.get(), sub=self.sub_var.get(),
                    premiere=OUTPUTS[self.output_var.get()] == "premiere"
                    and not self.quality_var.get().startswith("Audio"),
                    original=OUTPUTS[self.output_var.get()] == "original"
                    and not self.quality_var.get().startswith("Audio"),
                    browser=self.cookie_var.get(), cfile=self.cookie_file, par=int(self.par_var.get() or 2),
                    audio_lang=AUDIO_LANGS.get(self.lang_var.get(), ""))

    def launch(self, todo):
        self.retry_btn.pack_forget()
        self.overall_bar.set(0)
        self.overall_pct.configure(text="0%")
        self.update_overall()
        self.running = True
        self.cancel_flag.clear()
        self.start_btn.configure(state="disabled", text="Downloading…")
        self.stop_btn.configure(state="normal")
        threading.Thread(target=self.run_all, args=(todo, self.current_options()), daemon=True).start()

    def retry_failed(self):
        if self.running:
            return
        todo = [(i, *self.jobs[i]) for i, r in self.rows.items()
                if r.state in ("error", "skipped", "warn") and i in self.jobs]
        if not todo:
            return
        for i, *_ in todo:
            self.rows[i].update_row(status="Queued for retry", pct=0, state="queued")
            self.rows[i].pct_lbl.configure(text="0%")
        self.log(f"↻ Retrying {len(todo)} link{'s' if len(todo) > 1 else ''}…")
        self.launch(todo)

    def ask_ui(self, *a, **kw):
        """Show a Dialog from a worker thread and wait for the answer."""
        box, ev = {}, threading.Event()

        def run():
            box["r"] = Dialog.ask(self, *a, **kw)
            ev.set()
        self.ui(run)
        ev.wait()
        return box.get("r")

    def stop(self):
        self.cancel_flag.set()
        self.stop_btn.configure(state="disabled")
        self.log("Stopping… (current downloads will be cancelled)")

    def run_all(self, todo, o):
        if not self.tools_ready.is_set():
            self.log("Waiting for FFmpeg setup to finish…")
            for i, *_ in todo:
                self.set_row(i, status="Waiting for FFmpeg setup…")
            self.tools_ready.wait()
        others = [j for j in todo if j[2] != "TikTok"]
        tiktok = [j for j in todo if j[2] == "TikTok"]
        ok = 0
        if tiktok:
            for i, *_ in tiktok:
                self.set_row(i, status="Waiting — TikTok downloads after the other links (needs VPN)")
        # Phase 1: Instagram & co. Instagram blocks most VPNs (HTTP 429), so VPN should be OFF here.
        if others:
            vpn_sensitive = sorted({("YouTube" if p.startswith("YouTube") else p) for _, _, p in others
                                    if p == "Instagram" or p.startswith("YouTube")})
            if vpn_sensitive and tiktok_reachable():
                names = " and ".join(vpn_sensitive)
                ans = self.ask_ui(
                    "Turn off VPN", "🔌", "Please turn OFF your VPN",
                    f"{names} block most VPN connections (Instagram: error 429, YouTube: "
                    "“Sign in to confirm you're not a bot”).\n\n"
                    + ("Shooter will download your other links first and ask you to turn the VPN "
                       "back ON for TikTok at the end." if tiktok else f"Turn the VPN off to download {names}."),
                    [("keep", "Keep VPN on", False), ("go", "Continue", True)],
                    watch=(lambda: not tiktok_reachable(), "go", "Waiting for VPN to be turned off…"))
                if ans is None:
                    self.log("VPN check skipped.")
            ok += self.run_batch(others, o)
        # Phase 2: TikTok needs the VPN ON
        if tiktok and not self.cancel_flag.is_set():
            if tiktok_reachable():
                self.log("✓ VPN is on — downloading TikTok.")
                ok += self.run_batch(tiktok, o)
            else:
                ans = self.ask_ui(
                    "VPN required", "🌐", "Now turn ON your VPN for TikTok",
                    f"{len(tiktok)} TikTok link{'s' if len(tiktok) > 1 else ''} left. TikTok is blocked in India — "
                    "turn on your VPN (US, Singapore or UK servers work best). Shooter continues automatically.",
                    [("skip", "Skip TikTok", False), ("go", "Continue anyway", True)],
                    watch=(tiktok_reachable, "go", "Waiting for VPN…"))
                if ans in (None, "skip"):
                    for i, *_ in tiktok:
                        self.set_row(i, status="Skipped — VPN was off. Use “Retry failed” after turning it on.",
                                     state="skipped")
                else:
                    ok += self.run_batch(tiktok, o)
        self.q.put(("done", (ok, len(todo))))

    def run_batch(self, jobs, o):
        with ThreadPoolExecutor(max_workers=max(1, min(5, o["par"]))) as ex:
            return sum(1 for r in ex.map(lambda j: self.download_one(*j, o), jobs) if r)

    def download_one(self, iid, url, platform, o, attempt=0):
        if self.cancel_flag.is_set():
            self.set_row(iid, status="Cancelled", state="skipped")
            return False
        outdir = os.path.join(o["folder"], platform.replace(" / ", "-")) if o["sub"] else o["folder"]
        os.makedirs(outdir, exist_ok=True)
        self.set_row(iid, status="Fetching video info…", state="downloading")
        if platform == "Snapchat":
            url = normalize_snapchat(url)
        if platform == "TikTok" and re.search(r"tiktok\.com/(shortdrama|minis?)/", url, re.I):
            self.set_row(iid, status="Not supported  ·  TikTok Mini Drama episodes are protected (not normal "
                                     "TikTok videos) and can't be downloaded", state="error")
            self.log(f"✕ [TikTok] {url}\n   TikTok Mini Drama episodes play through TikTok's protected drama "
                     "player, not as normal videos — no downloader can save them.")
            return False
        final_files = []
        t_start = time.time()
        # A merged video downloads in 2 parts (video + audio): map them onto one 0–100% bar
        st = {"part": 0, "parts": 1, "last": 0.0, "lastpct": -1, "activity": time.time(),
              "stage": "Fetching video info", "phase": "fetch"}
        job_abort = threading.Event()

        def hook(d):
            if self.cancel_flag.is_set() or job_abort.is_set():
                raise yt_dlp.utils.DownloadCancelled("Stopped by user")
            st["activity"] = time.time()
            st["phase"] = "download"
            info = d.get("info_dict") or {}
            if not st.get("titled") and info.get("title"):
                st["titled"] = True
                self.set_row(iid, title=info["title"])
            if d["status"] == "downloading":
                st["parts"] = max(1, len(info.get("requested_formats") or [1]))
                tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                frac = d.get("downloaded_bytes", 0) / tot if tot else 0
                pct = min(0.99, (st["part"] + frac) / st["parts"])
                now = time.time()
                if now - st["last"] < 0.15 and abs(pct - st["lastpct"]) < 0.01:
                    return
                st["last"], st["lastpct"] = now, pct
                spd, eta = d.get("speed"), d.get("eta")
                bits = []
                if tot:
                    bits.append(f"{d.get('downloaded_bytes', 0) / 1048576:.1f} / {tot / 1048576:.1f} MB")
                if spd:
                    bits.append(f"{spd / 1048576:.2f} MB/s")
                if eta is not None:
                    bits.append(f"{int(eta) // 60}:{int(eta) % 60:02d} left")
                if st["parts"] > 1:
                    bits.append("video" if st["part"] == 0 else "audio")
                self.set_row(iid, status="Downloading  ·  " + "  ·  ".join(bits), pct=pct)
            elif d["status"] == "finished":
                st["part"] += 1
                if st["part"] >= st["parts"]:
                    self.set_row(iid, status="Merging & finishing…", pct=0.99, state="processing")

        def pp_hook(d):
            if d.get("status") == "finished" and d.get("postprocessor") in ("MoveFiles", "MoveFilesAfterDownload"):
                fp = (d.get("info_dict") or {}).get("filepath")
                if fp:
                    final_files.append(fp)

        ydl_opts = {
            "outtmpl": os.path.join(outdir, "%(uploader,channel,creator|Unknown).40B - "
                                            "%(title,description|video).70B [%(id)s].%(ext)s"),
            "windowsfilenames": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "logger": StageLogger(st),          # live "what is it doing" text + watchdog heartbeat
            "socket_timeout": 20,               # no network request may hang forever
            "extractor_retries": 2,
            "progress_hooks": [hook],
            "postprocessor_hooks": [pp_hook],
            "retries": 5,
            "fragment_retries": 10,
            # streamed videos come in pieces: several at once is faster, but Pinterest refuses too many
            "concurrent_fragment_downloads": 1 if o.get("safe") else (2 if platform == "Pinterest" else 6),
            "skip_unavailable_fragments": not o.get("safe"),
            "http_chunk_size": None if o.get("safe") else 10 * 1024 * 1024,  # avoids YouTube throttling
            "buffersize": 1024 * 1024,
            "continuedl": True,
            "overwrites": False,
            "fixup": "detect_or_warn",
            "http_headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                           "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"},
        }
        ydl_opts.update(build_format(o["quality"], platform, o["premiere"] or o.get("original", False),
                                     o.get("safe", False), h264_first=o.get("original", False),
                                     audio_lang=o.get("audio_lang", "")))
        if ydl_opts.get("http_chunk_size") is None:
            ydl_opts.pop("http_chunk_size", None)
        if self.ffmpeg:
            ydl_opts["ffmpeg_location"] = os.path.dirname(self.ffmpeg) if self.ffprobe else self.ffmpeg
        if self.js_name:
            ydl_opts["js_runtimes"] = {self.js_name: {"path": self.js_path}}
        if o["cfile"] and os.path.exists(o["cfile"]):
            ydl_opts["cookiefile"] = o["cfile"]
        elif o["browser"] and o["browser"] != "None":
            ydl_opts["cookiesfrombrowser"] = (o["browser"].lower(),)
        if o.get("yt_clients") and platform.startswith("YouTube"):
            ydl_opts["extractor_args"] = {"youtube": {"player_client": list(o["yt_clients"])}}

        try:
            info = self.run_with_watchdog(iid, ydl_opts, url, st, job_abort)
            if not final_files and info:
                for e in (info.get("entries") or [info]):
                    if e and e.get("requested_downloads"):
                        final_files += [r.get("filepath") for r in e["requested_downloads"] if r.get("filepath")]
            files = [f for f in dict.fromkeys(final_files) if f and os.path.exists(f)]
            if not files and info and info.get("id"):  # safety net: find the saved file by its [id]
                files = [str(f) for f in Path(outdir).glob(f"*[[]{glob_escape(info['id'])}[]].*")
                         if f.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v")]
            t_dl = time.time()
            note, not_ready = "", False
            if o["premiere"] and self.ffmpeg:
                self.premiere_fix(iid, files)
            elif o.get("original"):
                for fp in files:
                    _, label, ready = keep_original(self.ffmpeg, self.ffprobe, fp, self.log)
                    not_ready = not_ready or not ready
                    note = (f"Original · {label}" if ready else
                            f"⚠ {label}: this site has no H.264 version — Premiere will import audio only. "
                            "Switch Output to Premiere-ready and press Retry.")
            t_end = time.time()
            size = sum(os.path.getsize(f) for f in Path(outdir).glob("*") if f.is_file()
                       and info and info.get("id") and f"[{info['id']}]" in f.name)
            timing = f"{t_end - t_start:.0f}s"
            if t_end - t_dl >= 1:
                timing += f"  (download {t_dl - t_start:.0f}s · convert {t_end - t_dl:.0f}s)"
            title = (info or {}).get("title") or url
            want = o.get("audio_lang", "")
            if want and platform.startswith("YouTube") and info:
                got = next((f.get("language") or "" for f in (info.get("requested_formats") or [info])
                            if f.get("acodec") not in (None, "none")), "") or ""
                if got.lower().startswith(want):
                    note = (note + "  ·  " if note else "") + f"Audio: {LANG_NAMES[want]}"
                else:
                    note = (note + "  ·  " if note else "") + \
                        f"No {LANG_NAMES[want]} track on this video — original audio used"
            mb = f"{size / 1048576:.1f} MB in " if size else "in "
            extra = f"  ·  {note}" if note else f"  ·  saved to {outdir}"
            self.set_row(iid, status=f"Completed  ·  {mb}{timing}{extra}", state="warn" if not_ready else "done")
            self.log(f"✓ [{platform}] {title[:80]}  —  {mb}{timing}" + (f"  —  {note}" if note else ""))
            return True
        except Stalled as e:
            if not o.get("stall_retry"):
                self.log(f"   ↳ [{platform}] no response for {e.seconds}s while “{e.stage}” — retrying once…")
                self.set_row(iid, status=f"No response for {e.seconds}s — retrying…", pct=0, state="downloading")
                return self.download_one(iid, url, platform, dict(o, stall_retry=True), attempt)
            self.set_row(iid, status=f"Timed out  ·  no response for {e.seconds}s while “{e.stage}”. "
                                     "Check your internet / VPN and press Retry", state="error")
            self.log(f"✕ [{platform}] {url}\n   Timed out: no response for {e.seconds}s while “{e.stage}”.")
            return False
        except yt_dlp.utils.DownloadCancelled:
            self.set_row(iid, status="Cancelled", state="skipped")
            return False
        except Exception as e:
            msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
            if platform == "Snapchat":
                res = self.snapchat_fallback(iid, url, outdir, o)
                if res is True:
                    return True
                if isinstance(res, str):
                    msg = res
            low = msg.lower()
            if platform.startswith("YouTube") and "sign in to confirm" in low:
                tries = [["android_vr", "tv", "web_safari"], ["mweb", "web_embedded", "ios"]]
                step = o.get("yt_try", 0)
                if step < len(tries):
                    self.log(f"   ↳ YouTube bot check — trying another YouTube client ({step + 1}/{len(tries)})…")
                    self.set_row(iid, status="YouTube bot check — retrying another way…", pct=0, state="downloading")
                    return self.download_one(iid, url, platform, dict(o, yt_clients=tries[step], yt_try=step + 1),
                                             attempt)
                self.bot_check_hit = True
            if not o.get("safe") and ("file is empty" in low or "fragment" in low or "did not get any data" in low
                                      or "content too short" in low or "incomplete" in low):
                self.log(f"   ↳ {platform}: download came back empty — retrying in safe mode (one piece at a time)")
                self.set_row(iid, status="Retrying in safe mode…", pct=0, state="downloading")
                return self.download_one(iid, url, platform, dict(o, safe=True), attempt)
            if ("429" in msg or "rate-limit" in msg.lower() or "too many requests" in msg.lower()) and attempt < 2:
                wait = 20 * (attempt + 1)
                self.log(f"   ↳ {platform} is limiting requests — retrying in {wait}s (attempt {attempt + 2}/3)")
                for left in range(wait, 0, -1):
                    if self.cancel_flag.is_set():
                        self.set_row(iid, status="Cancelled", state="skipped")
                        return False
                    self.set_row(iid, status=f"{platform} is busy (429) — retrying in {left}s…", state="processing")
                    time.sleep(1)
                return self.download_one(iid, url, platform, o, attempt + 1)
            hint = self.hint_for(msg, platform)
            self.set_row(iid, status="Failed  ·  " + (hint or msg[:90]), state="error")
            self.log(f"✕ [{platform}] {url}\n   {msg[:300]}" + (f"\n   Tip: {hint}" if hint else ""))
            return False

    STALL_SECONDS = 75

    def run_with_watchdog(self, iid, ydl_opts, url, st, job_abort):
        """Run yt-dlp in its own thread and keep the row alive: shows what it's doing + seconds elapsed,
        and gives up (raises Stalled) if nothing at all happens for STALL_SECONDS."""
        box = {}

        def work():
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    box["info"] = ydl.extract_info(url, download=True)
            except BaseException as e:  # noqa: BLE001 — handed back to the caller
                box["err"] = e
        t = threading.Thread(target=work, daemon=True)
        t.start()
        started, shown = time.time(), None
        while t.is_alive():
            t.join(0.5)
            if self.cancel_flag.is_set():
                job_abort.set()
                raise yt_dlp.utils.DownloadCancelled("Stopped by user")
            quiet_for = time.time() - st["activity"]
            if quiet_for > self.STALL_SECONDS:
                job_abort.set()  # the abandoned attempt stops at its next step
                raise Stalled(int(quiet_for), st["stage"])
            if st["phase"] == "fetch":
                text = f"{st['stage']}…  {int(time.time() - started)}s"
                if quiet_for > 20:
                    text += f"  (waiting for the site — gives up after {self.STALL_SECONDS}s)"
                if text != shown:
                    shown = text
                    self.set_row(iid, status=text, busy=True)
            elif shown is not None and quiet_for > 15:
                text = f"Download paused — no data for {int(quiet_for)}s (gives up after {self.STALL_SECONDS}s)"
                if text != shown:
                    shown = text
                    self.set_row(iid, status=text)
        if "err" in box:
            raise box["err"]
        return box.get("info")

    def premiere_fix(self, iid, files):
        for n, fp in enumerate(files, 1):
            label = "Making Premiere-ready" + (f" ({n}/{len(files)})" if len(files) > 1 else "")
            self.set_row(iid, status=f"{label}…", state="processing", pct=0)

            def prog(f, label=label):
                self.set_row(iid, status=f"{label}  ·  {f * 100:.0f}%", pct=min(0.99, f))
            make_editor_friendly(self.ffmpeg, self.ffprobe, fp, self.log, prog)

    def snapchat_fallback(self, iid, url, outdir, o):
        """Direct download for Snapchat links yt-dlp can't handle (public Stories, profiles, new link styles)."""
        self.set_row(iid, status="Trying Snapchat direct download…", state="downloading")
        try:
            title, media = snapchat_media(url)
        except Exception as e:
            return f"Snapchat page could not be opened ({e})"
        if not media:
            return "No public video on this Snapchat link (private, friends-only or expired)"
        base = safe_name(title or "Snapchat")
        if title:
            self.set_row(iid, title=title)
        saved = []
        n = len(media)
        for i, mu in enumerate(media):
            def prog(got, total, i=i):
                frac = got / total if total else 0
                self.set_row(iid, pct=min(0.99, (i + frac) / n),
                             status=f"Downloading  ·  {i + 1} of {n}  ·  {got / 1048576:.1f}"
                                    + (f" / {total / 1048576:.1f} MB" if total else " MB"))
            name = base if n == 1 else f"{base} - {i + 1:02d}"
            dest = os.path.join(outdir, name)
            k = 2
            while any(os.path.exists(f"{dest}.{e}") for e in ("mp4", "jpg", "png", "webp")):
                dest = os.path.join(outdir, f"{name} ({k})")
                k += 1
            try:
                saved.append(download_file(mu, dest, prog, self.cancel_flag))
            except yt_dlp.utils.DownloadCancelled:
                self.set_row(iid, status="Cancelled", state="skipped")
                return False
            except Exception as e:
                self.log(f"   ↳ Snapchat item {i + 1} failed: {e}")
        if not saved:
            return "Snapchat media could not be downloaded"
        if o["premiere"] and self.ffmpeg:
            self.premiere_fix(iid, [f for f in saved if f.endswith(".mp4")])
        extra = f" ({len(saved)} files)" if len(saved) > 1 else ""
        self.set_row(iid, status=f"Completed{extra}  ·  saved to {outdir}", state="done")
        self.log(f"✓ [Snapchat] {(title or url)[:90]}{extra}")
        return True

    @staticmethod
    def hint_for(msg, platform):
        m = msg.lower()
        if "429" in m or "too many requests" in m:
            return ("Instagram blocked this connection (429) — turn OFF your VPN, or choose your browser "
                    "under Login cookies, then press Retry failed") if platform == "Instagram" else \
                   "Site is rate-limiting — wait a minute, then press Retry failed"
        if platform == "Snapchat" and ("private" in m or "no public video" in m or "unsupported" in m):
            return "Only public Spotlight / public Story links work (not private snaps or chats)"
        if platform == "TikTok" and any(k in m for k in ("timed out", "unable to download", "connection", "403",
                                                         "not available", "getaddrinfo", "blocked")):
            return "Turn ON your VPN (TikTok is blocked in India)"
        if "could not copy" in m and "cookie" in m:
            return "Chrome/Edge/Brave lock their cookies on Windows — use Firefox or a cookies.txt file"
        if "sign in to confirm" in m:
            return "YouTube bot check — turn OFF VPN, or log in with Firefox under Login cookies"
        if "dpapi" in m or "decrypt" in m and "cookie" in m or "app-bound" in m:
            return "Chrome/Edge/Brave lock their cookies on Windows — use Firefox or a cookies.txt file"
        if any(k in m for k in ("login", "cookies", "rate-limit", "private")):
            return "Login required — choose your browser under Login cookies"
        if "ffmpeg" in m or "ffprobe" in m:
            return "FFmpeg is missing — restart Shooter with internet on (it installs automatically)"
        if any(k in m for k in ("javascript", "n challenge", "signature")):
            return "Click “Update engine” at the bottom and restart"
        if "file is empty" in m:
            return "The site sent an empty video — press Retry failed in a minute, or try 720p quality"
        if "unsupported url" in m:
            return "This link is not supported"
        return ""

    def finish(self, result):
        ok, total = result
        self.running = False
        self.start_btn.configure(state="normal", text="⬇  Download All")
        self.stop_btn.configure(state="disabled")
        self.log(f"——— Finished: {ok} of {total} successful ———")
        n_fail = sum(1 for r in self.rows.values() if r.state in ("error", "skipped", "warn"))
        if n_fail:
            self.retry_btn.configure(text=f"↻  Retry ({n_fail})")
            self.retry_btn.pack(side="right", padx=(0, 8))
        if getattr(self, "bot_check_hit", False):
            self.bot_check_hit = False
            using_ff = self.cookie_var.get() == "Firefox" or bool(self.cookie_file)
            ans = Dialog.ask(
                self, "YouTube sign-in", "🤖", "YouTube wants to check you're not a bot",
                "YouTube blocked some downloads. Fix it in this order:\n\n"
                "1.  Turn OFF your VPN — YouTube flags most VPNs.\n"
                "2.  Log in to YouTube in Firefox, then choose Firefox under Login cookies.\n"
                "     (Chrome, Edge and Brave lock their cookies on Windows, so they can't be used.)\n"
                "3.  Wait 10–15 minutes if you downloaded a lot in a short time."
                + ("\n\nFirefox login is already selected — make sure you are signed in to YouTube in Firefox."
                   if using_ff else ""),
                [("close", "Close", False)] + ([] if using_ff else [("ff", "Use Firefox login & retry", True)])
                + ([("retry", "Retry now", True)] if using_ff else []))
            if ans == "ff":
                self.cookie_var.set("Firefox")
                self.cookie_file = ""
                self.cookie_btn.configure(text=self._cookie_text())
                self.save_cfg()
                self.after(300, self.retry_failed)
                return
            if ans == "retry":
                self.after(300, self.retry_failed)
                return
        if ok:
            ans = Dialog.ask(self, "Done", "✅", "Downloads complete",
                             f"{ok} of {total} video{'s' if total > 1 else ''} downloaded successfully.",
                             [("close", "Close", False), ("open", "Open folder", True)], accent=SUCCESS)
            if ans == "open":
                self.open_folder()
        else:
            Dialog.ask(self, "Failed", "⚠️", "Nothing was downloaded",
                       "Check the activity log for the reason and a tip to fix it.", [("ok", "OK", True)])

    def on_close(self):
        self.save_cfg()
        self.cancel_flag.set()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
