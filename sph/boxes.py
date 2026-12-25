"""Canonical 1280x720 detection boxes, thread-safe BoxBus, and optional ONNX detector stub.

Used by walking / hotel reach / helper / visual servoing to publish live bounding boxes
and aim crosshairs for the capture-excluded debug overlay (dragon/overlay.py).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Protocol, Sequence, runtime_checkable

import numpy as np

CANONICAL_W = 1280
CANONICAL_H = 720


@dataclass(frozen=True)
class DetectionBox:
    """Bounding box in canonical 1280x720 game coordinates."""

    x1: float
    y1: float
    x2: float
    y2: float
    label: str
    score: float = 1.0
    kind: str = 'target'
    color: str = '#00e676'

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) * 0.5

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) * 0.5

    @property
    def w(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def h(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def rect(self) -> tuple[float, float, float, float]:
        return (self.x1, self.y1, self.x2, self.y2)

    @classmethod
    def around(
        cls,
        cx: float,
        cy: float,
        w: float,
        h: float,
        label: str,
        score: float = 1.0,
        kind: str = 'target',
        color: str = '#00e676',
    ) -> DetectionBox:
        hw, hh = w * 0.5, h * 0.5
        return cls(
            x1=max(0.0, cx - hw),
            y1=max(0.0, cy - hh),
            x2=min(float(CANONICAL_W), cx + hw),
            y2=min(float(CANONICAL_H), cy + hh),
            label=label,
            score=score,
            kind=kind,
            color=color,
        )


class BoxBus:
    """Thread-safe bus for live detection boxes and aim crosshair with TTL expiry."""

    def __init__(self, ttl: float = 1.2, clock: Callable[[], float] = time.monotonic):
        self._ttl = max(0.05, float(ttl))
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: dict[str, tuple[float, tuple[DetectionBox, ...]]] = {}
        self._aim: tuple[float, float] | None = None
        self._aim_expires: float = 0.0

    def publish(
        self,
        boxes: Iterable[DetectionBox],
        *,
        aim: tuple[float, float] | None = None,
        ttl: float | None = None,
        source: str = 'default',
        update_aim: bool = True,
    ) -> None:
        """Publish a batch of boxes (and optional aim crosshair) under `source`."""
        now = self._clock()
        life = self._ttl if ttl is None else max(0.01, float(ttl))
        expires = now + life
        items = tuple(boxes)
        with self._lock:
            if items:
                self._entries[source] = (expires, items)
            else:
                self._entries.pop(source, None)
            if update_aim:
                if aim is not None:
                    self._aim = (float(aim[0]), float(aim[1]))
                    self._aim_expires = expires
                elif not items and not self._entries:
                    self._aim = None
                    self._aim_expires = 0.0

    def snapshot(self) -> tuple[list[DetectionBox], tuple[float, float] | None]:
        """Return all non-expired boxes and the current aim crosshair (if not expired)."""
        now = self._clock()
        out: list[DetectionBox] = []
        with self._lock:
            expired = [src for src, (exp, _) in self._entries.items() if now > exp]
            for src in expired:
                self._entries.pop(src, None)
            for _, items in self._entries.values():
                out.extend(items)
            if self._aim is not None and now > self._aim_expires:
                self._aim = None
                self._aim_expires = 0.0
            aim = self._aim
        return out, aim

    def clear(self, source: str | None = None) -> None:
        """Clear boxes for a specific source, or clear everything when source is None."""
        with self._lock:
            if source is None:
                self._entries.clear()
                self._aim = None
                self._aim_expires = 0.0
            else:
                self._entries.pop(source, None)
                if not self._entries:
                    self._aim = None
                    self._aim_expires = 0.0


BUS = BoxBus()


@runtime_checkable
class Detector(Protocol):
    """Protocol for pluggable object/marker detectors returning canonical 1280x720 boxes."""

    def detect(self, image: np.ndarray) -> list[DetectionBox]:
        ...


class OnnxBoxDetector:
    """Optional YOLO-nano ONNX detector stub (OpenVINO / ONNXRuntime ready, no weights required).

    When model weights or inference runtimes are absent, `available` is False and `detect()`
    gracefully returns an empty list so callers never crash.
    """

    def __init__(
        self,
        model_path: str | Path | None = None,
        labels: Mapping[int, str] | Sequence[str] = (),
        *,
        conf_threshold: float = 0.45,
        iou_threshold: float = 0.45,
        input_size: tuple[int, int] = (640, 640),
        providers: Sequence[str] | None = None,
        session=None,
    ):
        self.model_path = Path(model_path) if model_path else None
        self.labels = labels
        self.conf_threshold = float(conf_threshold)
        self.iou_threshold = float(iou_threshold)
        self.input_size = (int(input_size[0]), int(input_size[1]))
        self.providers = tuple(providers) if providers is not None else ('OpenVINOExecutionProvider', 'CPUExecutionProvider')
        self._session = session
        self._backend = 'custom' if session is not None else 'unavailable'
        if self._session is None and self.model_path is not None and self.model_path.is_file():
            self._try_load()

    def _try_load(self) -> None:
        assert self.model_path is not None
        try:
            import onnxruntime as ort  # type: ignore

            avail = set(ort.get_available_providers())
            chosen = [p for p in self.providers if p in avail] or ['CPUExecutionProvider']
            self._session = ort.InferenceSession(str(self.model_path), providers=chosen)
            self._backend = 'openvino' if 'OpenVINOExecutionProvider' in chosen else 'onnxruntime'
        except Exception:
            self._session = None
            self._backend = 'unavailable'

    @property
    def available(self) -> bool:
        return self._session is not None

    @property
    def backend(self) -> str:
        return self._backend

    def _label_for(self, class_id: int) -> str:
        if isinstance(self.labels, Mapping):
            return str(self.labels.get(class_id, f'cls_{class_id}'))
        if 0 <= class_id < len(self.labels):
            return str(self.labels[class_id])
        return f'cls_{class_id}'

    def detect(self, image: np.ndarray) -> list[DetectionBox]:
        """Run inference if session is available; otherwise return []."""
        if self._session is None or image is None or image.size == 0:
            return []
        h, w = image.shape[:2]
        if h <= 0 or w <= 0:
            return []
        in_w, in_h = self.input_size
        import cv2

        resized = cv2.resize(image, (in_w, in_h), interpolation=cv2.INTER_LINEAR)
        blob = resized[:, :, ::-1].astype(np.float32) / 255.0
        blob = np.transpose(blob, (2, 0, 1))[None, ...]

        input_name = self._session.get_inputs()[0].name
        outputs = self._session.run(None, {input_name: blob})
        if not outputs:
            return []
        preds = np.asarray(outputs[0], dtype=np.float32)
        if preds.ndim == 3:
            preds = preds[0]
        if preds.ndim != 2 or preds.shape[1] < 6:
            return []

        sx = CANONICAL_W / float(in_w)
        sy = CANONICAL_H / float(in_h)
        boxes: list[DetectionBox] = []
        for row in preds:
            x1, y1, x2, y2, score, cls_id = row[:6]
            if float(score) < self.conf_threshold:
                continue
            boxes.append(
                DetectionBox(
                    x1=max(0.0, min(float(CANONICAL_W), float(x1) * sx)),
                    y1=max(0.0, min(float(CANONICAL_H), float(y1) * sy)),
                    x2=max(0.0, min(float(CANONICAL_W), float(x2) * sx)),
                    y2=max(0.0, min(float(CANONICAL_H), float(y2) * sy)),
                    label=self._label_for(int(cls_id)),
                    score=float(score),
                    kind='onnx',
                )
            )
        return boxes
