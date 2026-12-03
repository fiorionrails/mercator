import unittest

from mercator.counting.door_counting import Counter, Detection, Door


def box(left, top, right, bottom):
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


class DoorCountingTests(unittest.TestCase):
    def setUp(self):
        self.counter = Counter([Door("Porta", box(0.25, 0.30, 0.75, 0.5),
                                     box(0.25, 0.5, 0.75, 0.7))])

    def feed(self, positions):
        for index, points in enumerate(positions):
            self.counter.observe([Detection(point, 0.25) for point in points], index / 6)

    def test_visible_crossings_count_once_in_each_direction(self):
        self.feed([[(0.5, y)] for y in (0.44, 0.46, 0.52, 0.55, 0.57, 0.51, 0.46, 0.44)])
        self.assertEqual(self.counter.counts["Porta"], {"entradas": 1, "saidas": 1})

    def test_tracks_lost_away_from_door_do_not_count(self):
        self.feed([[(0.14, 0.60)], [(0.17, 0.60)], [], [], [],
                   [(0.41, 0.40)], [(0.43, 0.42)]])
        self.assertEqual(self.counter.events, [])

    def test_one_frame_on_other_side_does_not_count(self):
        self.feed([[(0.5, y)] for y in (0.44, 0.46, 0.51, 0.48, 0.46)])
        self.assertEqual(self.counter.events, [])

    def test_two_people_crossing_together_have_separate_tracks(self):
        self.feed([[(0.35, y), (0.65, y)] for y in (0.44, 0.46, 0.52, 0.55)])
        self.assertEqual(self.counter.counts["Porta"], {"entradas": 2, "saidas": 0})
