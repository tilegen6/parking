"""Детекция региона пластины (ТЗ 2.2, «Этап 1»).

Интерфейс PlateDetector отделяет локализацию от OCR:
- WholeFrameDetector — отдаёт весь кадр как один регион. Подходит для синтетики
  (изображение и есть пластина) и для EasyOcr, который локализует текст сам.
- YoloPlateDetector — находит на кадре прямоугольник номера (YOLOv8) и отдаёт
  вырезанный кроп. Нужен на «грязных» полнокадровых фото/видео: OCR читает только
  пластину, а не весь текст сцены.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover — окружения без opencv
    cv2 = None  # type: ignore[assignment]

# Готовая pretrained-модель детекции номеров (YOLOv8). Авто-скачивается при первом
# использовании. Позже заменяется дообученной на казахстанских номерах (Roboflow/CVAT).
PLATE_MODEL_URL = (
    "https://huggingface.co/Koushim/yolov8-license-plate-detection/resolve/main/best.pt"
)


@dataclass
class Region:
    image: np.ndarray
    box: tuple[int, int, int, int] | None = None  # координаты в исходном кадре


class PlateDetector(ABC):
    @abstractmethod
    def detect(self, frame: np.ndarray) -> list[Region]: ...


class WholeFrameDetector(PlateDetector):
    def detect(self, frame: np.ndarray) -> list[Region]:
        return [Region(frame, None)]


class SyntheticPlateDetector(PlateDetector):
    """Детектор номерной плашки для СТЕНДА (демо-поток, тесты).

    Боевые ONNX-модели обучены на фотографиях машин и синтетический рендер не
    находят — на демо-потоке они не дают ни одного бокса. А без бокса нельзя
    проверить ни зону у шлагбаума, ни приближение машины, то есть весь сценарий
    открытия остаётся непроверяемым без выезда на объект.

    Здесь честный (пусть и простой) CV: плашка — тёмный прямоугольник на светлом
    фоне, ищем её по контурам. Для реальных кадров не предназначен.
    """

    def __init__(
        self,
        min_area_ratio: float = 0.001,
        glyph_max: int = 128,
        pad: float = 0.06,
    ) -> None:
        if cv2 is None:
            raise RuntimeError("SyntheticPlateDetector требует opencv-python (cv2)")
        self.min_area_ratio = min_area_ratio
        self.glyph_max = glyph_max  # темнее этого — считаем глифом
        self.pad = pad

    def detect(self, frame: np.ndarray) -> list[Region]:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        h, w = gray.shape[:2]
        # Ищем не саму плашку (она светлая, как и фон), а БЛОК ТЁМНЫХ ГЛИФОВ:
        # символы номера. Широкое горизонтальное закрытие сливает буквы в один
        # прямоугольник — это классический приём поиска текстовых блоков.
        mask = (gray < self.glyph_max).astype(np.uint8) * 255
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (31, 7))
        blocks = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(
            blocks, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )

        found: list[tuple[int, Region]] = []
        min_area = self.min_area_ratio * h * w
        for c in contours:
            x, y, cw, ch = cv2.boundingRect(c)
            if cw * ch < min_area or ch == 0:
                continue
            # Номер — вытянутый прямоугольник. Верхняя граница щедрая: контур
            # обнимает строку глифов (без полей плашки), и у мелкого дальнего
            # номера отношение доходит до ~11.
            if not (1.5 <= cw / ch <= 14.0):
                continue
            # немного расширяем: контур обнимает глифы, а OCR нужен весь знак
            dx, dy = int(cw * self.pad), int(ch * 0.25)
            x1, y1 = max(0, x - dx), max(0, y - dy)
            x2, y2 = min(w, x + cw + dx), min(h, y + ch + dy)
            crop = frame[y1:y2, x1:x2]
            if crop.size:
                area = (x2 - x1) * (y2 - y1)
                found.append((area, Region(crop, (x1, y1, x2, y2))))
        # самые крупные первыми: ближняя машина важнее дальней
        found.sort(key=lambda item: -item[0])
        return [region for _, region in found[:5]]


def default_model_path() -> str:
    return os.path.join(os.path.dirname(__file__), "models", "license_plate.pt")


def ensure_plate_model(path: str | None = None) -> str:
    """Вернуть путь к модели, скачав её при отсутствии."""
    path = path or os.environ.get("CV_PLATE_MODEL") or default_model_path()
    if os.path.exists(path):
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    from .util import ensure_ssl_certs

    ensure_ssl_certs()
    import urllib.request

    print(f"Скачиваю модель детекции номеров -> {path} ...")
    urllib.request.urlretrieve(PLATE_MODEL_URL, path)
    return path


class YoloPlateDetector(PlateDetector):
    """Детекция пластины YOLOv8: возвращает кропы найденных номеров."""

    def __init__(
        self,
        model_path: str | None = None,
        conf: float = 0.25,
        padding: float = 0.08,
    ) -> None:
        try:
            from ultralytics import YOLO
        except ImportError as e:
            raise RuntimeError(
                "ultralytics не установлен. `pip install ultralytics` "
                "или используйте --detector whole"
            ) from e
        self.conf = conf
        self.padding = padding
        self._model = YOLO(ensure_plate_model(model_path))

    def detect(self, frame: np.ndarray) -> list[Region]:
        results = self._model.predict(frame, conf=self.conf, verbose=False)
        h, w = frame.shape[:2]
        regions: list[tuple[float, Region]] = []
        for res in results:
            boxes = res.boxes
            if boxes is None:
                continue
            for box in boxes:  # type: ignore[attr-defined]  # Boxes итерируем в рантайме
                x1, y1, x2, y2 = (float(v) for v in box.xyxy[0].tolist())
                score = float(box.conf[0]) if box.conf is not None else 0.0
                pad_x = (x2 - x1) * self.padding
                pad_y = (y2 - y1) * self.padding
                ix1 = max(0, int(x1 - pad_x))
                iy1 = max(0, int(y1 - pad_y))
                ix2 = min(w, int(x2 + pad_x))
                iy2 = min(h, int(y2 + pad_y))
                crop = frame[iy1:iy2, ix1:ix2]
                if crop.size:
                    regions.append((score, Region(crop, (ix1, iy1, ix2, iy2))))
        # самые уверенные детекции первыми
        regions.sort(key=lambda t: t[0], reverse=True)
        return [r for _, r in regions]


class OpenImagePlateDetector(PlateDetector):
    """Детектор номеров open-image-models (ONNX YOLO-v9, модель с HF, без torch).

    Обучен на номерах -> точнее и легче, чем generic YOLO. Модель скачивается
    автоматически в кэш при первом использовании.
    """

    def __init__(
        self,
        detection_model: str = "yolo-v9-t-640-license-plate-end2end",
        conf: float = 0.25,
        pad_x: float = 0.06,
        pad_y: float = 0.14,
    ) -> None:
        from .util import ensure_ssl_certs

        ensure_ssl_certs()
        try:
            from open_image_models import LicensePlateDetector
        except ImportError as e:
            raise RuntimeError(
                "open-image-models не установлен. "
                '`pip install "open-image-models[onnx]"`'
            ) from e
        # Детектор даёт tight-бокс впритык к номеру — крайние символы срезаются по
        # краю кропа, и OCR теряет первый/последний знак. Немного расширяем (у
        # YoloPlateDetector такой запас уже был, здесь его не было).
        self.pad_x = pad_x
        self.pad_y = pad_y
        self._det = LicensePlateDetector(
            detection_model=detection_model,  # type: ignore[arg-type]
            conf_thresh=conf,
        )

    def detect(self, frame: np.ndarray) -> list[Region]:
        h, w = frame.shape[:2]
        regions: list[Region] = []
        for d in self._det.predict(frame):
            bb = d.bounding_box
            bw = max(0.0, float(bb.x2) - float(bb.x1))
            bh = max(0.0, float(bb.y2) - float(bb.y1))
            dx, dy = bw * self.pad_x, bh * self.pad_y
            x1 = max(0, int(bb.x1 - dx))
            y1 = max(0, int(bb.y1 - dy))
            x2 = min(w, int(bb.x2 + dx))
            y2 = min(h, int(bb.y2 + dy))
            crop = frame[y1:y2, x1:x2]
            if crop.size:
                regions.append(Region(crop, (x1, y1, x2, y2)))
        return regions
