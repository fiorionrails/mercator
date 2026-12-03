"""Run a local, offline door count on an already finished video."""

import argparse
import json
from pathlib import Path

from mercator import PROJECT_ROOT

from .door_counting import Counter, Detection, Door


INPUT_SIZE = 416


class PersonDetector:
    def __init__(self, model, cv, np):
        self.cv = cv
        self.np = np
        self.network = cv.dnn.readNetFromONNX(str(model))
        grids = []
        strides = []
        for stride in (8, 16, 32):
            size = INPUT_SIZE // stride
            y, x = np.indices((size, size))
            grids.append(np.column_stack((x.ravel(), y.ravel())))
            strides.append(np.full(size * size, stride))
        self.grid = np.concatenate(grids)
        self.strides = np.concatenate(strides)[:, None]

    def detect(self, frame):
        height, width = frame.shape[:2]
        scale = INPUT_SIZE / max(width, height)
        resized = self.cv.resize(frame, (round(width * scale), round(height * scale)))
        padded = self.np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, dtype=self.np.uint8)
        padded[:resized.shape[0], :resized.shape[1]] = resized
        self.network.setInput(self.cv.dnn.blobFromImage(padded))
        data = self.network.forward()[0]
        scores = data[:, 4] * data[:, 5]
        persons = (scores >= 0.30) & (data[:, 5:].argmax(axis=1) == 0)
        selected = data[persons]
        if not len(selected):
            return []
        centers = (selected[:, :2] + self.grid[persons]) * self.strides[persons] / scale
        sizes = self.np.exp(selected[:, 2:4]) * self.strides[persons] / scale
        boxes = self.np.concatenate((centers - sizes / 2, sizes), axis=1)
        keep = self.cv.dnn.NMSBoxes(boxes.tolist(), scores[persons].tolist(), 0.30, 0.45)
        detections = []
        for index in keep:
            x, y, w, h = boxes[index]
            feet = (float((x + w / 2) / width), float((y + h) / height))
            if all(0 <= coordinate <= 1 for coordinate in feet):
                detections.append(Detection(feet, float(h / height)))
        return detections


def load_doors(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    doors = []
    for door in data:
        name = door["nome"]
        polygons = (door["fora"], door["dentro"])
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Cada porta precisa de um nome.")
        for polygon in polygons:
            if len(polygon) < 3 or any(
                len(point) != 2 or not all(0 <= position <= 1 for position in point)
                for point in polygon
            ):
                raise ValueError(f"Zona inválida em {name}. Use vértices normalizados em ordem.")
        doors.append(Door(name, *polygons))
    if not doors or len({door.name for door in doors}) != len(doors):
        raise ValueError("A calibração precisa ter portas com nomes distintos.")
    return doors


def make_preview(cv, np, frame, doors, path):
    height, width = frame.shape[:2]
    preview = frame.copy()
    overlay = frame.copy()
    for door in doors:
        for zone, caption, color in (
            (door.outside, "FORA", (50, 170, 255)),
            (door.inside, "DENTRO", (75, 215, 95)),
        ):
            contour = np.array([(round(x * width), round(y * height)) for x, y in zone], dtype=np.int32)
            cv.fillPoly(overlay, [contour], color)
            cv.polylines(preview, [contour], True, color, 3)
            x, y = contour.mean(axis=0).astype(int)
            cv.putText(preview, caption, (x - 24, y + 6), cv.FONT_HERSHEY_SIMPLEX, 0.65, color, 2)
        x, y = door.outside[0]
        cv.putText(preview, door.name, (int(x * width), int(y * height) - 12),
                   cv.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv.addWeighted(overlay, 0.25, preview, 0.75, 0, preview)
    path.write_bytes(cv.imencode(".png", preview)[1].tobytes())


def count_video(path, detector, doors, preview):
    cv, np = detector.cv, detector.np
    capture = cv.VideoCapture(str(path), cv.CAP_FFMPEG)
    if not capture.isOpened():
        raise ValueError("Não foi possível abrir o vídeo.")
    fps = capture.get(cv.CAP_PROP_FPS) or 15
    stride = max(1, round(fps / 6))
    counter = Counter(doors)
    frame_index, sampled, detections_seen = 0, 0, 0
    try:
        while capture.grab():
            if frame_index % stride == 0:
                ok, frame = capture.retrieve()
                if not ok:
                    raise ValueError(f"Falha ao ler o quadro {frame_index}.")
                if not sampled and preview:
                    make_preview(cv, np, frame, doors, preview)
                detections = detector.detect(frame)
                when = capture.get(cv.CAP_PROP_POS_MSEC) / 1000 or frame_index / fps
                counter.observe(detections, when)
                sampled += 1
                detections_seen += len(detections)
            frame_index += 1
    finally:
        capture.release()
    if not sampled:
        raise ValueError("O vídeo não contém quadros legíveis.")
    return {
        "video": path.name,
        "quadros_analisados": sampled,
        "deteccoes_somadas_nos_quadros": detections_seen,
        "total": {
            direction: sum(counts[direction] for counts in counter.counts.values())
            for direction in ("entradas", "saidas")
        },
        "por_porta": counter.counts,
        "eventos": counter.events,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--doors", type=Path, default=PROJECT_ROOT / "config.doors.json")
    parser.add_argument("--model", type=Path, default=PROJECT_ROOT / ".venv" / "assets" / "yolox_nano.onnx")
    parser.add_argument("--preview", type=Path, help="grava a imagem das zonas em PNG")
    args = parser.parse_args()
    try:
        import cv2
        import numpy

        if args.preview and args.preview.suffix.lower() != ".png":
            parser.error("--preview aceita um caminho .png")
        cv2.setNumThreads(2)
        doors = load_doors(args.doors)
        detector = PersonDetector(args.model, cv2, numpy)
        result = count_video(args.video, detector, doors, args.preview)
    except (OSError, ValueError, ImportError, KeyError, TypeError) as error:
        parser.exit(1, f"Contagem interrompida: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
