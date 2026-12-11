"""In-memory camera image quality, baseline, and crop-change checks."""

from __future__ import annotations

from enum import StrEnum
from typing import cast

import cv2
import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field

MIN_FRAME_MEAN = 8.0
MIN_FRAME_LAPLACIAN_VARIANCE = 18.0
MAX_GLARE_FRACTION = 0.40
SIGNATURE_EDGE = 64
MOVED_BASELINE_DISTANCE = 0.28
CROP_CHANGE_DISTANCE = 0.08
type NormalizedBox = tuple[float, float, float, float]
type GrayImage = NDArray[np.uint8]


class LensOutcome(StrEnum):
    """Deterministic result of checking a frame before any model call."""

    CLEAR = "clear"
    CAMERA_CANT_SEE = "CAMERA_CANT_SEE"
    CAMERA_MOVED = "CAMERA_MOVED"
    UNCLEAR = "UNCLEAR"


class LensResult(BaseModel):
    """In-memory image analysis result; signatures can be persisted as metadata."""

    model_config = ConfigDict(frozen=True)

    outcome: LensOutcome
    meaningful_change: bool
    baseline_signature: bytes = Field(repr=False)
    crop_digest: str | None = None
    frame_too_dark: bool = False


def check_frame(
    frame_bytes: bytes,
    *,
    baseline_signature: bytes | None = None,
    previous_crop_digest: str | None = None,
    crop_bbox: NormalizedBox | None = None,
) -> LensResult:
    """Check blackout, blur, glare, camera movement, and crop change in memory.

    The JPEG bytes are decoded to a grayscale image and are never written to
    disk. The returned compact signatures contain resized grayscale pixels,
    not the original frame.
    """
    image = cv2.imdecode(np.frombuffer(frame_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise ValueError("frame_bytes must contain a decodable image")
    grayscale = cast(GrayImage, cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
    mean_luma = float(np.mean(grayscale))
    blur_score = float(cv2.Laplacian(grayscale, cv2.CV_64F).var())
    glare_fraction = float(np.count_nonzero(grayscale >= 250)) / float(grayscale.size)
    signature = _signature(grayscale)

    if mean_luma < MIN_FRAME_MEAN:
        return LensResult(
            outcome=LensOutcome.CAMERA_CANT_SEE,
            meaningful_change=False,
            baseline_signature=signature,
            frame_too_dark=True,
        )
    if blur_score < MIN_FRAME_LAPLACIAN_VARIANCE:
        return LensResult(
            outcome=LensOutcome.CAMERA_CANT_SEE,
            meaningful_change=False,
            baseline_signature=signature,
        )
    if glare_fraction > MAX_GLARE_FRACTION:
        return LensResult(
            outcome=LensOutcome.CAMERA_CANT_SEE,
            meaningful_change=False,
            baseline_signature=signature,
        )
    if baseline_signature is not None and (
        _normalized_distance(signature, baseline_signature) > MOVED_BASELINE_DISTANCE
    ):
        return LensResult(
            outcome=LensOutcome.CAMERA_MOVED,
            meaningful_change=False,
            baseline_signature=signature,
        )

    try:
        crop = _crop(grayscale, crop_bbox)
    except ValueError:
        return LensResult(
            outcome=LensOutcome.UNCLEAR,
            meaningful_change=False,
            baseline_signature=signature,
        )
    crop_digest = _perceptual_digest(crop)
    meaningful_change = (
        previous_crop_digest is None
        or _digest_distance(crop_digest, previous_crop_digest) > CROP_CHANGE_DISTANCE
    )
    return LensResult(
        outcome=LensOutcome.CLEAR,
        meaningful_change=meaningful_change,
        baseline_signature=signature,
        crop_digest=crop_digest,
    )


def _crop(image: GrayImage, bbox: NormalizedBox | None) -> GrayImage:
    """Take a validated normalized crop, or use the full frame."""
    if bbox is None:
        return image
    left, top, right, bottom = bbox
    if not all(0.0 <= value <= 1.0 for value in bbox) or left >= right or top >= bottom:
        raise ValueError("crop_bbox must be a positive normalized rectangle")
    height, width = image.shape
    x1, y1 = int(left * width), int(top * height)
    x2, y2 = int(right * width), int(bottom * height)
    if x2 <= x1 or y2 <= y1:
        raise ValueError("crop_bbox is too small for this frame")
    return image[y1:y2, x1:x2]


def _signature(image: GrayImage) -> bytes:
    """Return a compact, normalized grayscale representation."""
    normalized = cast(
        GrayImage,
        cv2.resize(image, (SIGNATURE_EDGE, SIGNATURE_EDGE), interpolation=cv2.INTER_AREA),
    )
    return normalized.tobytes()


def _decode_signature(signature: bytes) -> GrayImage:
    """Validate and reshape a persisted grayscale signature."""
    expected_size = SIGNATURE_EDGE * SIGNATURE_EDGE
    if len(signature) != expected_size:
        raise ValueError("baseline_signature has an invalid size")
    return np.frombuffer(signature, dtype=np.uint8).reshape((SIGNATURE_EDGE, SIGNATURE_EDGE))


def _normalized_distance(left: bytes, right: bytes) -> float:
    """Return mean absolute grayscale difference on a normalized 0..1 scale."""
    left_image, right_image = _decode_signature(left), _decode_signature(right)
    difference = cast(GrayImage, cv2.absdiff(left_image, right_image))
    return float(np.mean(difference)) / 255.0


def _perceptual_digest(image: GrayImage) -> str:
    """Build a compact difference hash for comparisons across camera frames."""
    normalized = cast(GrayImage, cv2.resize(image, (9, 8), interpolation=cv2.INTER_AREA))
    bits = normalized[:, 1:] > normalized[:, :-1]
    value = 0
    for bit in bits.flat:
        value = (value << 1) | int(bit)
    return f"{value:016x}"


def _digest_distance(left: str, right: str) -> float:
    """Return normalized Hamming distance between two 64-bit crop digests."""
    if len(left) != 16 or len(right) != 16:
        raise ValueError("crop digest must contain 16 hexadecimal characters")
    try:
        difference = int(left, 16) ^ int(right, 16)
    except ValueError as error:
        raise ValueError("crop digest must be hexadecimal") from error
    return difference.bit_count() / 64.0
