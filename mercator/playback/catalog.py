"""Find playable clips and map their durations onto a single timeline."""

import ctypes
import json
import subprocess
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

from mercator.recording.windows_process import bind, close_handle


_open_file = bind(
    "CreateFileW", wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
)
_volume_paths = bind(
    "GetVolumePathNamesForVolumeNameW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.LPWSTR,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
)
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_VIDEO_EXTENSIONS = {".mp4", ".mkv"}


@dataclass(frozen=True)
class Clip:
    path: Path
    milliseconds: int


class Timeline:
    def __init__(self, clips=()):
        self.clips = tuple(clips)
        ends = tuple(accumulate(clip.milliseconds for clip in self.clips))
        self.starts = (0, *ends[:-1]) if ends else ()
        self.length = ends[-1] if ends else 0

    def locate(self, milliseconds):
        if not self.clips:
            raise ValueError("A linha do tempo está vazia.")
        position = max(0, min(self.length - 1, int(milliseconds)))
        index = bisect_right(self.starts, position) - 1
        return index, position - self.starts[index]


def mounted_folder(storage):
    buffer = ctypes.create_unicode_buffer(1024)
    required = wintypes.DWORD()
    volume_name = str(storage.volume).rstrip("\\") + "\\"
    if _volume_paths(volume_name, buffer, len(buffer), ctypes.byref(required)):
        for mount in buffer[:required.value].split("\0"):
            if mount:
                return Path(mount) / storage.camera.relative_to(storage.volume)
    return None


def is_closed(path):
    # Request read sharing only. This fails while FFmpeg still has a write handle.
    file_handle = _open_file(str(path), 0x80000000, 1, None, 3, 0, None)
    if file_handle is None or file_handle == _INVALID_HANDLE:
        return False
    close_handle(file_handle)
    return True


def probe_clip(path, ffprobe):
    if not is_closed(path):
        return None
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=True,
        )
        info = json.loads(result.stdout)
        duration = round(float(info["format"]["duration"]) * 1000)
        if info.get("streams") and duration > 0:
            return Clip(path, duration)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, OverflowError):
        pass
    return None


def scan_folder(folder, ffprobe, recovery=None):
    if not folder.is_dir():
        raise OSError(f"Pasta de gravações indisponível: {folder}")
    alternatives = {}
    for directory in (recovery, folder):
        if directory is None or not directory.is_dir():
            continue
        for clip in directory.rglob("*"):
            if clip.suffix.lower() in _VIDEO_EXTENSIONS and clip.is_file():
                alternatives.setdefault(clip.relative_to(directory), []).append(clip)

    def probe(paths):
        for path in paths:
            if clip := probe_clip(path, ffprobe):
                return clip
        return None

    ordered = sorted(alternatives, key=lambda path: (path.name.lower(), str(path).lower()))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = tuple(pool.map(probe, (alternatives[path] for path in ordered)))
    return tuple(clip for clip in results if clip), results.count(None)
