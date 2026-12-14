"""Two-stage, non-identifying package presence classification for doorstep crops."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Literal, Protocol, cast

import cv2
import numpy as np
from langchain_aws import ChatBedrockConverse
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.settings import VisionSettings

_PACKAGE_SYSTEM_PROMPT = (
    "Classify only whether a package is visibly waiting in the supplied camera frame or "
    "automatically selected doorstep region. "
    "Do not identify, describe, or analyze people. Do not make security, intruder, or "
    "emergency claims. Return only a JSON object with one `classification` field whose "
    "value is PACKAGE_PRESENT, NO_PACKAGE, or UNCLEAR. Use UNCLEAR when the crop does "
    "not provide clear evidence."
)
_PACKAGE_SIGNATURE_EDGE = 64
_MIN_PACKAGE_CHANGE_RATIO = 0.005
_MAX_PACKAGE_CHANGE_RATIO = 0.35


def package_crop_signature(frame: bytes) -> bytes:
    """Return a compact grayscale reference for a package-area crop."""
    image = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise ValueError("Package crop must contain a decodable image")
    grayscale = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    normalized = cv2.resize(
        grayscale,
        (_PACKAGE_SIGNATURE_EDGE, _PACKAGE_SIGNATURE_EDGE),
        interpolation=cv2.INTER_AREA,
    )
    return normalized.tobytes()


def package_change_qualifies(current_signature: bytes, reference_signature: bytes | None) -> bool:
    """Require a clear, localized object-sized change after global light compensation."""
    return package_change_region(current_signature, reference_signature) is not None


def package_change_region(
    current_signature: bytes, reference_signature: bytes | None
) -> tuple[float, float, float, float] | None:
    """Return a padded normalized box around the largest object-sized frame change."""
    expected = _PACKAGE_SIGNATURE_EDGE * _PACKAGE_SIGNATURE_EDGE
    if len(current_signature) != expected:
        raise ValueError("Current package signature has an invalid size")
    if reference_signature is None:
        return None
    if len(reference_signature) != expected:
        raise ValueError("Reference package signature has an invalid size")
    current = np.frombuffer(current_signature, dtype=np.uint8).reshape(
        (_PACKAGE_SIGNATURE_EDGE, _PACKAGE_SIGNATURE_EDGE)
    )
    reference = np.frombuffer(reference_signature, dtype=np.uint8).reshape(
        (_PACKAGE_SIGNATURE_EDGE, _PACKAGE_SIGNATURE_EDGE)
    )
    difference = current.astype(np.int16) - reference.astype(np.int16)
    light_shift = int(np.median(difference))
    residual = np.abs(difference - light_shift).astype(np.uint8)
    _, changed = cv2.threshold(residual, 24, 255, cv2.THRESH_BINARY)
    changed = cv2.morphologyEx(
        changed,
        cv2.MORPH_OPEN,
        np.ones((3, 3), dtype=np.uint8),
    )
    changed = cv2.morphologyEx(
        changed,
        cv2.MORPH_CLOSE,
        np.ones((5, 5), dtype=np.uint8),
    )
    count, _, stats, _ = cv2.connectedComponentsWithStats(changed, connectivity=8)
    total_pixels = _PACKAGE_SIGNATURE_EDGE * _PACKAGE_SIGNATURE_EDGE
    candidates: list[tuple[int, int, int, int, int]] = []
    for component_index in range(1, count):
        x, y, width, height, area = (int(value) for value in stats[component_index])
        ratio = area / total_pixels
        if not _MIN_PACKAGE_CHANGE_RATIO <= ratio <= _MAX_PACKAGE_CHANGE_RATIO:
            continue
        if width == 0 or height == 0:
            continue
        aspect_ratio = width / height
        if 0.15 <= aspect_ratio <= 6.0 and x >= 0 and y >= 0:
            candidates.append((x, y, width, height, area))
    if not candidates:
        return None

    x, y, width, height, _ = max(candidates, key=lambda candidate: candidate[4])
    pad_x = max(2, round(width * 0.35))
    pad_y = max(2, round(height * 0.35))
    left = max(0, x - pad_x)
    top = max(0, y - pad_y)
    right = min(_PACKAGE_SIGNATURE_EDGE, x + width + pad_x)
    bottom = min(_PACKAGE_SIGNATURE_EDGE, y + height + pad_y)
    return (
        left / _PACKAGE_SIGNATURE_EDGE,
        top / _PACKAGE_SIGNATURE_EDGE,
        right / _PACKAGE_SIGNATURE_EDGE,
        bottom / _PACKAGE_SIGNATURE_EDGE,
    )


class PackageClassification(StrEnum):
    """Bounded package state returned to worker orchestration."""

    PACKAGE_PRESENT = "PACKAGE_PRESENT"
    NO_PACKAGE = "NO_PACKAGE"
    UNCLEAR = "UNCLEAR"


class PackageClassificationResponse(BaseModel):
    """Structured Nova Lite response for a single doorstep crop."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    classification: PackageClassification


class PackageModel(Protocol):
    """Typed subset of ChatBedrockConverse used by the package classifier."""

    def invoke(self, input: list[BaseMessage]) -> object:
        """Return a message containing a structured package classification."""
        ...


class StructuredPackageModelFactory(Protocol):
    """Typed subset of ChatBedrockConverse structured-output construction."""

    def with_structured_output(
        self,
        schema: type[BaseModel],
        *,
        method: Literal["prompt_prefill"],
    ) -> PackageModel:
        """Bind a Pydantic response schema using Nova-compatible JSON prefill."""
        ...


class PackageDetector:
    """Classify a qualifying changed package crop with Nova Lite."""

    def __init__(
        self,
        settings: VisionSettings,
        model: PackageModel | None = None,
    ) -> None:
        self._settings = settings
        self._model = model if model is not None else _create_model(settings)

    def classify(self, frame: bytes) -> PackageClassification:
        """Classify package presence without persisting or describing crop contents."""
        if not self._settings.bedrock_enabled:
            raise SureSightError("NOT_ALLOWED", "Package vision analysis is disabled")
        if not frame:
            raise SureSightError("VALIDATION", "Package crop is empty")
        model = self._model
        if model is None:
            raise RuntimeError("Enabled package analysis has no ChatBedrockConverse model")
        response = model.invoke(
            [
                SystemMessage(content=_PACKAGE_SYSTEM_PROMPT),
                HumanMessage(
                    content=(
                        "Classify the package state in this supplied camera image using the "
                        "required "
                        "JSON schema. The image is supplied as in-memory JPEG bytes."
                    )
                ),
                HumanMessage(
                    content=[
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": base64.b64encode(frame).decode("ascii"),
                            },
                        }
                    ]
                ),
            ]
        )
        return _classification_from_response(response)


def _create_model(settings: VisionSettings) -> PackageModel | None:
    """Build the existing configured Converse model without making a network request."""
    if not settings.bedrock_enabled:
        return None
    model_id = settings.bedrock_model_id
    region = settings.aws_region
    if model_id is None or region is None:
        raise ValueError("Enabled package analysis requires a Bedrock model ID and AWS region")
    model = cast(
        StructuredPackageModelFactory,
        ChatBedrockConverse(
            model=model_id,
            region_name=region,
            temperature=0,
            max_tokens=128,
        ),
    )
    return model.with_structured_output(
        PackageClassificationResponse,
        method="prompt_prefill",
    )


def _classification_from_response(response: object) -> PackageClassification:
    """Validate strict JSON output, treating malformed or unsupported output as unclear."""
    content = getattr(response, "content", response)
    if isinstance(content, PackageClassificationResponse):
        return content.classification
    if isinstance(content, Mapping):
        try:
            return PackageClassificationResponse.model_validate(content).classification
        except (TypeError, ValueError):
            return PackageClassification.UNCLEAR
    text = _message_text(content)
    if text is None:
        return PackageClassification.UNCLEAR
    try:
        decoded = json.loads(text)
        if not isinstance(decoded, Mapping):
            return PackageClassification.UNCLEAR
        return PackageClassificationResponse.model_validate(decoded).classification
    except (json.JSONDecodeError, TypeError, ValueError):
        return PackageClassification.UNCLEAR


def _message_text(content: object) -> str | None:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for raw_part in cast(list[object], content):
        if not isinstance(raw_part, Mapping):
            continue
        part = cast(Mapping[str, object], raw_part)
        text = part.get("text")
        if isinstance(text, str):
            parts.append(text)
    return "\n".join(parts) if parts else None
