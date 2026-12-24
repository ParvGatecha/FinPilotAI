"""OpenCV image preprocessing and quality diagnostics for scanned documents."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from app.core.exceptions import AppError


@dataclass(frozen=True)
class PreprocessedImageResult:
    """Preprocessed PNG image bytes and diagnostic image quality metrics."""

    png_bytes: bytes
    width: int
    height: int
    blur_score: float
    contrast_std: float
    deskew_angle: float
    quality_score: float
    is_low_quality: bool


def _estimate_and_deskew(gray: np.ndarray) -> tuple[np.ndarray, float]:
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    _, thresh = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) < 50:
        return gray, 0.0

    angle = cv2.minAreaRect(coords)[-1]
    angle = -(90 + angle) if angle < -45 else -angle

    if abs(angle) < 0.5 or abs(angle) > 15.0:
        return gray, 0.0

    height, width = gray.shape[:2]
    center = (width // 2, height // 2)
    matrix = cv2.getRotationMatrix2D(center, float(angle), 1.0)
    rotated = cv2.warpAffine(
        gray,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return rotated, round(float(angle), 2)


def preprocess_image_for_ocr(image_bytes: bytes) -> PreprocessedImageResult:
    """Decode, assess quality, deskew, denoise, and enhance contrast via OpenCV."""
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if decoded is None:
        raise AppError(
            message="Uploaded image could not be decoded.",
            code="INVALID_IMAGE_FILE",
            status_code=400,
        )

    height, width = decoded.shape[:2]
    gray = cv2.cvtColor(decoded, cv2.COLOR_BGR2GRAY)

    # Upscale small/low-res captures to improve OCR character separation
    if min(width, height) < 700:
        scale = 2.0
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    # Compute blur on lightly denoised grayscale so sensor noise does not inflate sharpness
    blur_probe = cv2.GaussianBlur(gray, (3, 3), 0)
    blur_score = float(cv2.Laplacian(blur_probe, cv2.CV_64F).var())
    contrast_std = float(gray.std())

    deskewed, deskew_angle = _estimate_and_deskew(gray)
    denoised = cv2.bilateralFilter(deskewed, d=5, sigmaColor=50, sigmaSpace=50)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(denoised)

    # Normalized quality score [0.0, 1.0]
    blur_component = min(1.0, blur_score / 120.0)
    contrast_component = min(1.0, contrast_std / 50.0)
    resolution_component = min(1.0, min(width, height) / 800.0)
    quality_score = round(
        0.45 * blur_component + 0.35 * contrast_component + 0.20 * resolution_component,
        3,
    )
    is_low_quality = quality_score < 0.45 or blur_score < 25.0 or contrast_std < 18.0

    ok, encoded = cv2.imencode(".png", enhanced)
    if not ok:
        raise AppError(
            message="Failed to encode preprocessed image.",
            code="IMAGE_PROCESSING_FAILED",
            status_code=500,
        )

    return PreprocessedImageResult(
        png_bytes=encoded.tobytes(),
        width=width,
        height=height,
        blur_score=round(blur_score, 2),
        contrast_std=round(contrast_std, 2),
        deskew_angle=deskew_angle,
        quality_score=quality_score,
        is_low_quality=is_low_quality,
    )
