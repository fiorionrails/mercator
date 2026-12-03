import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from mercator.playback.catalog import Clip, Timeline, scan_folder
from mercator.playback.live import find_relay, recording_state
from mercator.playback.server import byte_range, preview_time


class PlaybackTests(unittest.TestCase):
    def test_live_requires_a_recent_recording_and_a_local_relay(self):
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "status.json"
            now = datetime.now().astimezone()
            state = {"time": now.isoformat(), "status": "recording"}
            state_file.write_text(json.dumps(state), encoding="utf-8")
            self.assertEqual(recording_state(state_file), state)
            state["time"] = (now - timedelta(minutes=2)).isoformat()
            state_file.write_text(json.dumps(state), encoding="utf-8")
            self.assertIsNone(recording_state(state_file))
        with patch("mercator.playback.live.subprocess.run") as query:
            self.assertIsNone(find_relay("invalid"))
            query.assert_not_called()
            query.return_value.stdout = "http://192.0.2.10:1234/padaria.ts"
            self.assertIsNone(find_relay("2027-01-02_03-04-05_abcdef12"))
            query.return_value.stdout = "http://127.0.0.1:1234/padaria.ts"
            self.assertEqual(find_relay("2027-01-02_03-04-05_abcdef12"), query.return_value.stdout)

    def test_range_supports_browser_seeks_and_rejects_ranges_past_eof(self):
        self.assertEqual(byte_range(None, 100), (0, 99))
        self.assertEqual(byte_range("bytes=20-24", 100), (20, 24))
        self.assertEqual(byte_range("bytes=80-", 100), (80, 99))
        self.assertEqual(byte_range("bytes=-10", 100), (90, 99))
        with self.assertRaises(ValueError):
            byte_range("bytes=100-", 100)

    def test_preview_time_stays_within_the_selected_clip(self):
        self.assertEqual(preview_time("t=20", 60000), 20000)
        self.assertEqual(preview_time("t=60", 60000), 59850)
        self.assertEqual(preview_time("t=3", 60), 0)
        for query in ("", "t=-1", "t=nope", "t=1&t=9"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                preview_time(query, 60000)

    def test_seek_crosses_clip_boundaries_without_resetting_the_clock(self):
        timeline = Timeline((Clip(Path("a.mp4"), 1000), Clip(Path("b.mp4"), 2500)))
        self.assertEqual(timeline.length, 3500)
        self.assertEqual(timeline.locate(999), (0, 999))
        self.assertEqual(timeline.locate(1000), (1, 0))
        self.assertEqual(timeline.locate(2300), (1, 1300))
        self.assertEqual(timeline.locate(3500), (1, 2499))

    def test_catalog_prefers_recovered_clip_and_skips_unavailable_file(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "recordings"
            recovered = Path(directory) / "recovered"
            original.mkdir()
            recovered.mkdir()
            paths = (
                original / "01.mp4",
                original / "03.mp4",
                original / "04.mp4",
                recovered / "03.mp4",
            )
            for path in paths:
                path.touch()
            with patch("mercator.playback.catalog.probe_clip",
                       side_effect=lambda path, _: Clip(path, 1000) if path != paths[2] else None):
                clips, skipped = scan_folder(original, "ffprobe", recovered)
            self.assertEqual([clip.path for clip in clips], [paths[0], paths[3]])
            self.assertEqual(skipped, 1)
