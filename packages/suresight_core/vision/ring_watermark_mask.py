"""Mask Ring's corner stamps from temporary camera-analysis copies."""

from __future__ import annotations

import cv2
import numpy as np

RING_STAMP_TOP_HEIGHT_RATIO = 0.13
RING_STAMP_LEFT_WIDTH_RATIO = 0.20
RING_STAMP_RIGHT_WIDTH_RATIO = 0.30
RING_STAMP_INPAINT_RADIUS = 5


def mask_ring_watermark_corners(frame: bytes) -> bytes:
    """Remove corner overlays in memory before analysis; never alter delivered media.

    Ring's image-download documentation identifies the logo and metadata corners
    but does not publish their dimensions. These conservative ratios are local
    geometry choices for full-resolution frames and may need hardware review.
    """
    decoded = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
    if decoded is None or decoded.size == 0:
        raise ValueError("frame must contain a decodable image")
    height, width = decoded.shape[:2]
    top = max(1, round(height * RING_STAMP_TOP_HEIGHT_RATIO))
    left = max(1, round(width * RING_STAMP_LEFT_WIDTH_RATIO))
    right = max(1, round(width * RING_STAMP_RIGHT_WIDTH_RATIO))
    mask = np.zeros((height, width), dtype=np.uint8)
    mask[:top, :left] = 255
    mask[:top, width - right :] = 255
    repaired = cv2.inpaint(decoded, mask, RING_STAMP_INPAINT_RADIUS, cv2.INPAINT_TELEA)
    encoded, output = cv2.imencode(".jpg", repaired, [cv2.IMWRITE_JPEG_QUALITY, 100])
    if not encoded:
        raise ValueError("frame corner mask could not be encoded")
    return output.tobytes()
