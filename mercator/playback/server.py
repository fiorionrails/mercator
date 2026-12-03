"""Serve the Mercator recording player on this computer."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import webbrowser
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, urlsplit

from mercator.recording.recorder import read_config
from mercator.recording.storage import Storage

from .catalog import mounted_folder, scan_folder
from .live import find_relay, live_video, recording_state


WEB = Path(__file__).with_name("web")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/player.css": ("player.css", "text/css; charset=utf-8"),
    "/player.js": ("player.js", "text/javascript; charset=utf-8"),
}


def byte_range(header, length):
    if not header:
        return 0, length - 1
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
    if not match or not any(match.groups()) or not length:
        raise ValueError("Invalid range")
    first, last = match.groups()
    if not first:
        if int(last) == 0:
            raise ValueError("Invalid suffix length")
        return max(0, length - int(last)), length - 1
    start = int(first)
    end = min(length - 1, int(last)) if last else length - 1
    if start > end:
        raise ValueError("Range outside file")
    return start, end


def preview_time(query, length):
    requested = parse_qs(query, max_num_fields=4).get("t", [])
    if len(requested) != 1 or not re.fullmatch(r"[0-9]{1,8}", requested[0]):
        raise ValueError("Invalid preview time")
    return min(int(requested[0]) * 1000, max(0, length - 150))


class Library:
    def __init__(self, folder, recovery, state, ffprobe, ffmpeg, live_frame_rate=None):
        self.folder = folder
        self.recovery = recovery
        self.state = state
        self.ffprobe = ffprobe
        self.ffmpeg = ffmpeg
        self.live_frame_rate = live_frame_rate
        self.files = {}
        self.scan_lock = Lock()
        self.frame_slots = BoundedSemaphore(2)
        self.live_slots = BoundedSemaphore(2)

    def list_clips(self):
        with self.scan_lock:
            clips, skipped = scan_folder(self.folder, self.ffprobe, self.recovery)
            items, files = [], {}
            for clip in clips:
                key = hashlib.sha256(str(clip.path).encode()).hexdigest()[:20]
                files[key] = clip
                try:
                    start = datetime.strptime(clip.path.stem, "%Y-%m-%d_%H-%M-%S")
                except ValueError:
                    start = datetime.fromtimestamp(clip.path.stat().st_mtime)
                items.append({
                    "id": key, "name": clip.path.name, "duration": clip.milliseconds / 1000,
                    "start": start.isoformat(timespec="seconds"),
                })
            self.files.update(files)
        active = recording_state(self.state) is not None
        return {
            "clips": sorted(items, key=lambda item: item["start"]), "skipped": skipped,
            "active": active, "live": active and self.live_frame_rate is not None,
        }

    @lru_cache(maxsize=160)
    def frame(self, clip, milliseconds, width):
        with self.frame_slots:
            snapshot = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-threads", "2",
                 "-ss", f"{milliseconds / 1000:.3f}", "-i", str(clip.path), "-map", "0:v:0",
                 "-vf", f"scale={width}:-2", "-frames:v", "1",
                 "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=12,
            )
        if not snapshot.stdout:
            raise OSError("Quadro indisponível")
        return snapshot.stdout


class PlayerServer(ThreadingHTTPServer):
    def __init__(self, address, library):
        self.library = library
        super().__init__(address, PlayerRequest)


class PlayerRequest(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        url = urlsplit(self.path)
        path = url.path
        try:
            if path in STATIC:
                name, mime = STATIC[path]
                self.send_bytes((WEB / name).read_bytes(), mime)
            elif path == "/api/clips":
                self.send_bytes(json.dumps(self.server.library.list_clips()).encode(), "application/json")
            elif path == "/api/live":
                self.send_live()
            elif match := re.fullmatch(r"/api/clips/([0-9a-f]{20})/(video|poster|preview)", path):
                clip = self.server.library.files.get(match[1])
                if not clip:
                    self.send_error(404)
                elif match[2] == "poster":
                    self.send_bytes(self.server.library.frame(clip, 0, 960), "image/jpeg")
                elif match[2] == "preview":
                    self.send_preview(clip, url.query)
                else:
                    self.send_video(clip)
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, subprocess.SubprocessError):
            self.send_error(503, "Arquivo indisponível")

    def headers_for(self, status, mime, length):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'")

    def send_bytes(self, data, mime):
        self.headers_for(200, mime, len(data))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(data)

    def send_preview(self, clip, query):
        try:
            time = preview_time(query, clip.milliseconds)
        except ValueError:
            self.send_error(400)
            return
        self.send_bytes(self.server.library.frame(clip, time, 320), "image/jpeg")

    def send_live(self):
        library = self.server.library
        state = recording_state(library.state)
        if not library.live_frame_rate or not state or not library.live_slots.acquire(blocking=False):
            self.send_error(503, "Sinal ao vivo indisponível")
            return
        try:
            source = find_relay(state.get("session", ""))
            if not source:
                self.send_error(503, "Sinal ao vivo indisponível")
                return
            if self.command == "HEAD":
                self.headers_for(200, "video/mp4", None)
                self.end_headers()
                return
            with live_video(library.ffmpeg, source, library.live_frame_rate) as stream:
                chunk = stream.read1(64 * 1024)
                if not chunk:
                    self.send_error(503, "Sinal ao vivo indisponível")
                    return
                self.headers_for(200, "video/mp4", None)
                self.end_headers()
                while chunk:
                    self.wfile.write(chunk)
                    chunk = stream.read1(64 * 1024)
        finally:
            library.live_slots.release()

    def send_video(self, clip):
        with clip.path.open("rb") as stream:
            length = stream.seek(0, 2)
            request_range = self.headers.get("Range")
            try:
                first, last = byte_range(request_range, length)
            except ValueError:
                self.headers_for(416, "text/plain", 0)
                self.send_header("Content-Range", f"bytes */{length}")
                self.end_headers()
                return
            mime = "video/mp4" if clip.path.suffix.lower() == ".mp4" else "video/x-matroska"
            remaining = last - first + 1
            self.headers_for(206 if request_range else 200, mime, remaining)
            self.send_header("Accept-Ranges", "bytes")
            if request_range:
                self.send_header("Content-Range", f"bytes {first}-{last}/{length}")
            self.end_headers()
            if self.command != "GET":
                return
            stream.seek(first)
            while remaining:
                chunk = stream.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, help="pasta de gravações")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    settings = read_config()
    ffprobe, ffmpeg = (shutil.which(settings[name]) for name in ("ffprobe", "ffmpeg"))
    if not ffprobe or not ffmpeg:
        parser.error("FFmpeg e FFprobe são necessários.")
    volume = settings["storage_volume"]
    default = mounted_folder(Storage(volume)) if volume else None
    folder = args.folder or default
    if folder is None or not folder.is_dir():
        parser.error("Conecte o HD das gravações ou informe uma pasta com --folder.")
    root = default.parent.parent if default and folder.resolve() == default.resolve() else None
    library = Library(
        folder, root / "recovered" if root else None,
        root / "state" / "status.json" if root else None, ffprobe, ffmpeg,
        settings["camera_frame_rate"] if root and settings["vlc"] else None,
    )
    try:
        with PlayerServer(("127.0.0.1", args.port), library) as server:
            address = f"http://127.0.0.1:{server.server_port}/"
            print(address, flush=True)
            if not args.no_browser:
                webbrowser.open(address)
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
