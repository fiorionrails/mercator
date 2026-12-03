"""Count short, visible person tracks crossing calibrated door zones."""

from dataclasses import dataclass, field
from math import dist


def contains(point, polygon):
    """Return whether a point is inside a clockwise or anticlockwise convex polygon."""
    x, y = point
    cross_products = [
        (bx - ax) * (y - ay) - (by - ay) * (x - ax)
        for (ax, ay), (bx, by) in zip(polygon, [*polygon[1:], polygon[0]])
    ]
    return all(value >= 0 for value in cross_products) or all(
        value <= 0 for value in cross_products
    )


@dataclass(frozen=True)
class Door:
    name: str
    outside: list
    inside: list

    def side(self, point):
        outside = contains(point, self.outside)
        inside = contains(point, self.inside)
        if outside == inside:
            return None
        return "outside" if outside else "inside"


@dataclass(frozen=True)
class Detection:
    feet: tuple
    height: float


@dataclass
class DoorState:
    confirmed: str | None = None
    seen: float = 0.0
    candidate: str | None = None
    repeats: int = 0

    def observe(self, side, when):
        if self.confirmed and when - self.seen > 0.9:
            self.confirmed = None
        if side is None or side == self.confirmed:
            if side is not None:
                self.seen = when
            self.candidate = None
            self.repeats = 0
            return None
        self.repeats = self.repeats + 1 if side == self.candidate else 1
        self.candidate = side
        if self.repeats < 2:
            return None
        previous = self.confirmed
        self.confirmed = side
        self.seen = when
        self.candidate = None
        self.repeats = 0
        if previous:
            return "entradas" if side == "inside" else "saidas"
        return None


@dataclass
class Track:
    detection: Detection
    when: float
    doors: dict = field(default_factory=dict)


class Counter:
    def __init__(self, doors):
        self.doors = doors
        self.tracks = []
        self.counts = {door.name: {"entradas": 0, "saidas": 0} for door in doors}
        self.events = []

    def observe(self, detections, when):
        self.tracks = [track for track in self.tracks if when - track.when <= 0.5]
        matches = []
        for index, track in enumerate(self.tracks):
            for number, detection in enumerate(detections):
                old_height, new_height = track.detection.height, detection.height
                if min(old_height, new_height) < 0.45 * max(old_height, new_height):
                    continue
                distance = dist(track.detection.feet, detection.feet)
                reach = max(0.025, min(0.11, max(old_height, new_height) * 0.55))
                if distance <= reach:
                    matches.append((distance, index, number))

        paired = set()
        used = set()
        for _, index, number in sorted(matches):
            if index not in used and number not in paired:
                self.update(self.tracks[index], detections[number], when)
                used.add(index)
                paired.add(number)
        for number, detection in enumerate(detections):
            if number not in paired:
                track = Track(detection, when)
                self.update(track, detection, when)
                self.tracks.append(track)

    def update(self, track, detection, when):
        track.detection = detection
        track.when = when
        for door in self.doors:
            state = track.doors.setdefault(door.name, DoorState())
            movement = state.observe(door.side(detection.feet), when)
            if movement:
                self.counts[door.name][movement] += 1
                self.events.append({"porta": door.name, "sentido": movement, "segundos": round(when, 2)})
