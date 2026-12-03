import io
import json
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mercator.recording import recorder, windows_process
from mercator.recording.storage import Storage, StorageError
from mercator.recording.windows_process import Instance, InstanceRunning, request_stop


class RecorderTests(unittest.TestCase):
    def setUp(self):
        instance_id = uuid.uuid4().hex
        names = patch.multiple(
            windows_process,
            MUTEX_NAME=rf"Local\PadariaAnalyticsTest-{instance_id}",
            EVENT_NAME=rf"Local\PadariaAnalyticsTestStop-{instance_id}",
        )
        names.start()
        self.addCleanup(names.stop)

    def test_password_is_escaped_and_diagnostics_omit_url(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                "RTSP_PASSWORD=@ a%/#=\nRTSP_IP=192.0.2.10\n", encoding="utf-8",
            )
            with patch.object(recorder, "PROJECT_ROOT", root):
                url = recorder.camera_url()
        self.assertIn("%40%20a%25%2F%23%3D@192.0.2.10:554/onvif1", url)
        progress = recorder.Progress()
        progress.read_errors(io.StringIO(f"{url}: method DESCRIBE failed: 401 Unauthorized\n"))
        self.assertTrue(progress.authentication_failed)
        self.assertNotIn("rtsp://", progress.error)

    def test_missing_camera_ip_explains_local_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("RTSP_PASSWORD=exemplo\n", encoding="utf-8")
            with patch.object(recorder, "PROJECT_ROOT", root), self.assertRaisesRegex(ValueError, "RTSP_IP"):
                recorder.camera_url()

    def test_drive_letter_cannot_be_used_as_recording_volume(self):
        with self.assertRaises(StorageError):
            Storage("E:\\PadariaAnalytics")

    def test_storage_limits_block_recording_without_deletion(self):
        settings = {"min_free_gb": 30, "max_recording_gb": 400}
        for free, recorded in [(30, 1), (50, 400)]:
            storage = SimpleNamespace(usage=lambda: (free * recorder.GB, recorded * recorder.GB))
            with self.assertRaises(StorageError):
                recorder.check_storage(storage, settings)

    def test_instance_lock_and_stop_signal(self):
        with Instance() as first:
            self.assertFalse(first.wait(0))
            with self.assertRaises(InstanceRunning):
                with Instance():
                    self.fail("ocupou uma segunda instância")
            self.assertTrue(request_stop())
            self.assertTrue(first.wait(0))
        self.assertFalse(request_stop())
        with Instance() as next_instance:
            self.assertFalse(next_instance.wait(0))

    def test_failed_sessions_back_off_and_reconnect(self):
        current_time = 0
        attempts = []

        def wait(seconds):
            nonlocal current_time
            current_time += seconds
            return False

        def session_end(command, storage, settings, session, instance, deadline, progress):
            attempts.append((current_time, session.name))
            if len(attempts) == 4:
                progress.frame = 10
                return "stopped"
            return "conexão interrompida"

        with tempfile.TemporaryDirectory() as directory:
            storage = SimpleNamespace(camera=Path(directory))
            settings = {"segment_seconds": 300, "camera_frame_rate": 15}
            with (
                patch.object(recorder, "check_storage"), patch.object(recorder, "store_status"),
                patch.object(recorder.time, "monotonic", side_effect=lambda: current_time),
                patch.object(recorder, "run_session", side_effect=session_end),
                self.assertLogs("cam01", level="INFO"),
            ):
                result = recorder.supervise(
                    settings, storage, "ffmpeg", "rtsp://example.invalid",
                    SimpleNamespace(wait=wait), 60,
                )
        self.assertEqual(result, 0)
        self.assertEqual([start for start, _ in attempts], [0, 5, 15, 35])
        self.assertEqual(len({name for _, name in attempts}), 4)

    def test_segmented_capture_copies_hevc_without_audio_and_stops(self):
        tools = recorder.read_config()
        ffmpeg = shutil.which(tools["ffmpeg"])
        ffprobe = shutil.which(tools["ffprobe"])
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg e FFprobe necessários para o teste sintético.")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.mkv"
            subprocess.run([
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=10",
                "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=44100",
                "-t", "4", "-c:v", "libx265", "-preset", "ultrafast",
                "-x265-params", "pools=1:frame-threads=1:keyint=10:min-keyint=10:scenecut=0:log-level=error:bframes=0",
                "-c:a", "aac", str(source),
            ], check=True, capture_output=True, timeout=25)
            session = root / "session"
            session.mkdir()
            storage = SimpleNamespace(state=root)
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats",
                "-stats_period", "1", "-progress", "pipe:1",
                "-re", "-stream_loop", "-1", "-i", str(source),
                *recorder.recording_options(session, 2, 10),
            ]
            progress = recorder.Progress()
            with Instance() as instance, patch.object(recorder, "check_storage", return_value={}):
                self.assertEqual(recorder.run_session(
                    command, storage, tools, session, instance, time.monotonic() + 6, progress,
                ), "stopped")
            self.assertGreater(progress.frame, 0)
            segments = list(session.glob("*.mp4"))
            self.assertGreaterEqual(len(segments), 2)
            for segment in segments:
                result = subprocess.run([
                    ffprobe, "-v", "error", "-show_entries",
                    "stream=codec_name,codec_type,codec_tag_string:format=format_name",
                    "-of", "json", str(segment),
                ], check=True, capture_output=True, timeout=10)
                metadata = json.loads(result.stdout)
                self.assertIn("mp4", metadata["format"]["format_name"].split(","))
                self.assertEqual(metadata["streams"], [
                    {"codec_name": "hevc", "codec_type": "video", "codec_tag_string": "hvc1"},
                ])

    def test_collapsed_input_timestamps_receive_a_playable_duration(self):
        tools = recorder.read_config()
        ffmpeg, ffprobe = (shutil.which(tools[name]) for name in ("ffmpeg", "ffprobe"))
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg e FFprobe necessários para o teste sintético.")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mkv"
            broken = root / "collapsed.mp4"
            run = {"check": True, "capture_output": True, "timeout": 20}
            subprocess.run([
                ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10",
                "-frames:v", "20", "-c:v", "libx265",
                "-x265-params", "pools=1:log-level=error:bframes=0", str(source),
            ], **run)
            subprocess.run([
                ffmpeg, "-v", "error", "-i", str(source), "-c:v", "copy",
                "-bsf:v", "setts=ts=N:duration=1", str(broken),
            ], **run)
            subprocess.run([
                ffmpeg, "-v", "error", "-i", str(broken),
                *recorder.recording_options(root, 300, 10),
            ], **run)
            repaired = next(root.glob("20*.mp4"))
            for clip, limit in ((broken, 0.5), (repaired, 2.0)):
                probe = subprocess.run([
                    ffprobe, "-v", "error", "-show_entries", "format=duration",
                    "-of", "csv=p=0", str(clip),
                ], **run)
                duration = float(probe.stdout)
                if clip == broken:
                    self.assertLess(duration, limit)
                else:
                    self.assertAlmostEqual(duration, limit, places=1)
