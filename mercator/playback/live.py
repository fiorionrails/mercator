"""Read the recorder's local relay and serve a live copy of its video."""

import json
import re
import subprocess
from contextlib import contextmanager
from datetime import datetime

from mercator.recording.recorder import packet_timestamps
from mercator.recording.windows_process import ProcessJob


def recording_state(path):
    if path:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            age = datetime.now().astimezone() - datetime.fromisoformat(state["time"])
            if state["status"] == "recording" and 0 <= age.total_seconds() < 90:
                return state
        except (OSError, KeyError, ValueError, TypeError):
            pass
    return None


def find_relay(session):
    if not isinstance(session, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_[0-9a-f]{8}", session,
    ):
        return None
    # Only emit the loopback URL belonging to the active recording session.
    command = (
        "$process = Get-CimInstance Win32_Process -Filter \"Name = 'ffmpeg.exe'\" | "
        f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('\\recordings\\cam01\\{session}\\') }} | "
        "Select-Object -First 1; "
        "if ($process) { [regex]::Match($process.CommandLine, 'http://127\\.0\\.0\\.1:\\d{1,5}/padaria\\.ts').Value }"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=8, text=True,
    )
    endpoint = result.stdout.strip()
    if re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}/padaria\.ts", endpoint):
        return endpoint
    return None


@contextmanager
def live_video(ffmpeg, endpoint, frame_rate):
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-rw_timeout", "12000000",
        "-analyzeduration", "2000000", "-i", endpoint, "-map", "0:v:0", "-an",
        "-c:v", "copy", "-tag:v", "hvc1", "-bsf:v", packet_timestamps(frame_rate),
        "-movflags", "+empty_moov+default_base_moof+frag_keyframe",
        "-frag_duration", "1000000", "-flush_packets", "1", "-f", "mp4", "pipe:1",
    ]
    with ProcessJob() as job, subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        try:
            job.attach(process.pid)
            yield process.stdout
        finally:
            if process.poll() is None:
                process.terminate()
