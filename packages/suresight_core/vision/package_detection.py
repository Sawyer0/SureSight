"""Two-stage, non-identifying package presence classification for doorstep crops."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Literal, Protocol, cast

from langchain_aws import ChatBedrockConverse
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.settings import VisionSettings

_BOX_LIKE_LABELS = frozenset({"box", "cardboard box", "carton", "package", "parcel"})
_PACKAGE_SYSTEM_PROMPT = (
    "Classify only whether a package is visibly waiting inside the supplied doorstep crop. "
    "Do not identify, describe, or analyze people. Do not make security, intruder, or "
    "emergency claims. Return only a JSON object with one `classification` field whose "
    "value is PACKAGE_PRESENT, NO_PACKAGE, or UNCLEAR. Use UNCLEAR when the crop does "
    "not provide clear evidence."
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


class RekognitionLabelsClient(Protocol):
    """Typed subset of the boto3 Rekognition client used as a cheap prefilter."""

    def detect_labels(self, **kwargs: object) -> Mapping[str, object]:
        """Return labels and instance boxes for the supplied in-memory image bytes."""
        ...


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
    """Gate Nova Lite with a box-like Rekognition label unless a delivery event arrives."""

    def __init__(
        self,
        settings: VisionSettings,
        rekognition: RekognitionLabelsClient,
        model: PackageModel | None = None,
    ) -> None:
        self._settings = settings
        self._rekognition = rekognition
        self._model = model if model is not None else _create_model(settings)

    def classify(
        self,
        frame: bytes,
        *,
        package_delivery: bool = False,
    ) -> PackageClassification:
        """Classify package presence without persisting or describing crop contents."""
        if not self._settings.bedrock_enabled:
            raise SureSightError("NOT_ALLOWED", "Package vision analysis is disabled")
        if not frame:
            raise SureSightError("VALIDATION", "Package crop is empty")
        model = self._model
        if model is None:
            raise RuntimeError("Enabled package analysis has no ChatBedrockConverse model")
        if not package_delivery:
            labels = self._rekognition.detect_labels(Image={"Bytes": frame})
            if not _has_box_like_instance(labels):
                return PackageClassification.NO_PACKAGE
        response = model.invoke(
            [
                SystemMessage(content=_PACKAGE_SYSTEM_PROMPT),
                HumanMessage(
                    content=(
                        "Classify the package state in this doorstep crop using the required "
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


def _has_box_like_instance(response: Mapping[str, object]) -> bool:
    """Require a known package-like label with at least one detected instance box."""
    labels = response.get("Labels")
    if not isinstance(labels, list):
        return False
    for raw_label in cast(list[object], labels):
        if not isinstance(raw_label, Mapping):
            continue
        label = cast(Mapping[str, object], raw_label)
        name = label.get("Name")
        instances = label.get("Instances")
        if not isinstance(name, str) or name.casefold() not in _BOX_LIKE_LABELS:
            continue
        if not isinstance(instances, list):
            continue
        if any(_has_bounding_box(instance) for instance in cast(list[object], instances)):
            return True
    return False


def _has_bounding_box(instance: object) -> bool:
    if not isinstance(instance, Mapping):
        return False
    fields = cast(Mapping[str, object], instance)
    box = fields.get("BoundingBox")
    if not isinstance(box, Mapping):
        return False
    coordinates = cast(Mapping[str, object], box)
    left, top, width, height = (
        coordinates.get(name) for name in ("Left", "Top", "Width", "Height")
    )
    values = (left, top, width, height)
    if any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in values):
        return False
    left_value, top_value, width_value, height_value = (
        float(cast(int | float, value)) for value in values
    )
    return (
        0 <= left_value < 1
        and 0 <= top_value < 1
        and width_value > 0
        and height_value > 0
        and left_value + width_value <= 1
        and top_value + height_value <= 1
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
