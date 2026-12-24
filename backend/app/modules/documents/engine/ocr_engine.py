"""OCR abstraction and PaddleOCR fallback adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import cv2
import numpy as np

from app.core.exceptions import AppError


@dataclass(frozen=True)
class OCRBlock:
    """Single recognized text span with bounding box and confidence."""

    text: str
    confidence: float
    page: int
    bbox: list[float] | None = None


@dataclass(frozen=True)
class OCRResult:
    """Aggregated OCR output for one document page."""

    full_text: str
    mean_confidence: float
    blocks: list[OCRBlock] = field(default_factory=list)


class OCREngine(Protocol):
    """Protocol implemented by PaddleOCR and test OCR adapters."""

    def extract_text(self, image_bytes: bytes, *, page_number: int) -> OCRResult: ...


class PaddleOCREngine:
    """Lazy-initialized PaddleOCR engine for scanned PDFs and image uploads."""

    def __init__(self, *, lang: str = "en") -> None:
        self.lang = lang
        self._ocr: Any | None = None

    def _get_engine(self) -> Any:
        if self._ocr is not None:
            return self._ocr
        try:
            from paddleocr import PaddleOCR  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AppError(
                message=(
                    "PaddleOCR is required for scanned document OCR fallback. "
                    "Install the 'processing' optional dependency group."
                ),
                code="OCR_ENGINE_UNAVAILABLE",
                status_code=503,
            ) from exc

        self._ocr = PaddleOCR(use_angle_cls=True, lang=self.lang, show_log=False)
        return self._ocr

    def extract_text(self, image_bytes: bytes, *, page_number: int) -> OCRResult:
        engine = self._get_engine()
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None:
            raise AppError("Unable to decode image for OCR.", code="INVALID_IMAGE", status_code=400)

        raw_result = engine.ocr(image, cls=True)
        blocks: list[OCRBlock] = []
        lines: list[str] = []
        confidences: list[float] = []

        for page_items in raw_result or []:
            if not page_items:
                continue
            for item in page_items:
                coords, text_pair = item[0], item[1]
                text = str(text_pair[0]).strip()
                conf = float(text_pair[1])
                if not text:
                    continue
                xs = [float(pt[0]) for pt in coords]
                ys = [float(pt[1]) for pt in coords]
                bbox = [min(xs), min(ys), max(xs), max(ys)]
                blocks.append(OCRBlock(text=text, confidence=conf, page=page_number, bbox=bbox))
                lines.append(text)
                confidences.append(conf)

        mean_conf = round(sum(confidences) / len(confidences), 3) if confidences else 0.0
        return OCRResult(full_text="\n".join(lines), mean_confidence=mean_conf, blocks=blocks)


def get_default_ocr_engine() -> OCREngine:
    """Return the configured production PaddleOCR engine."""
    return PaddleOCREngine()
