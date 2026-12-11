"""OpenSpec: camera-state-routine-triggers package classification requirements."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import cast

import pytest
from langchain_core.messages import BaseMessage

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.package_detection import (
    PackageClassification,
    PackageDetector,
)
from suresight_core.vision.settings import VisionSettings


class _Rekognition:
    def __init__(self, response: Mapping[str, object] | None = None) -> None:
        self.response = response or {"Labels": []}
        self.calls: list[dict[str, object]] = []

    def detect_labels(self, **kwargs: object) -> Mapping[str, object]:
        self.calls.append(kwargs)
        return self.response


class _Model:
    def __init__(self, content: object) -> None:
        self.content = content
        self.calls: list[list[BaseMessage]] = []

    def invoke(self, input: list[BaseMessage]) -> object:
        self.calls.append(input)
        return SimpleNamespace(content=self.content)


def _settings() -> VisionSettings:
    return VisionSettings(
        bedrock_enabled=True,
        bedrock_model_id="test-nova-lite",
        aws_region="us-east-1",
    )


def _box_labels() -> Mapping[str, object]:
    return {
        "Labels": [
            {
                "Name": "Package",
                "Instances": [
                    {"BoundingBox": {"Left": 0.1, "Top": 0.2, "Width": 0.4, "Height": 0.3}}
                ],
            }
        ]
    }


def test_rekognition_box_prefilter_gates_structured_nova_classification() -> None:
    image = b"jpeg-crop"
    rekognition = _Rekognition(_box_labels())
    model = _Model('{"classification":"PACKAGE_PRESENT"}')
    detector = PackageDetector(_settings(), rekognition, model)

    result = detector.classify(image)

    assert result is PackageClassification.PACKAGE_PRESENT
    assert rekognition.calls == [{"Image": {"Bytes": image}}]
    messages = model.calls[0]
    assert "Do not identify, describe, or analyze people" in str(messages[0].content)
    encoded = messages[2].content
    assert isinstance(encoded, list)
    content_part = encoded[0]
    assert isinstance(content_part, dict)
    content_fields = cast(Mapping[str, object], content_part)
    source = content_fields["source"]
    assert isinstance(source, dict)
    source_fields = cast(Mapping[str, object], source)
    assert source_fields["type"] == "base64"
    encoded_image = source_fields["data"]
    assert isinstance(encoded_image, str)
    assert base64.b64decode(encoded_image) == image


def test_no_box_like_instance_returns_no_package_without_nova_call() -> None:
    rekognition = _Rekognition(
        cast(
            Mapping[str, object],
            {"Labels": [{"Name": "Porch", "Instances": [{"BoundingBox": {}}]}]},
        )
    )
    model = _Model('{"classification":"PACKAGE_PRESENT"}')
    detector = PackageDetector(_settings(), rekognition, model)

    assert detector.classify(b"jpeg-crop") is PackageClassification.NO_PACKAGE
    assert len(rekognition.calls) == 1
    assert model.calls == []


def test_box_like_label_requires_a_valid_bounding_box() -> None:
    rekognition = _Rekognition(
        cast(
            Mapping[str, object],
            {"Labels": [{"Name": "Package", "Instances": [{"BoundingBox": {}}]}]},
        )
    )
    model = _Model('{"classification":"PACKAGE_PRESENT"}')
    detector = PackageDetector(_settings(), rekognition, model)

    assert detector.classify(b"jpeg-crop") is PackageClassification.NO_PACKAGE
    assert model.calls == []


def test_package_delivery_bypasses_rekognition_and_classifies_with_nova() -> None:
    rekognition = _Rekognition({"Labels": []})
    model = _Model(json.dumps({"classification": "NO_PACKAGE"}))
    detector = PackageDetector(_settings(), rekognition, model)

    result = detector.classify(b"jpeg-crop", package_delivery=True)

    assert result is PackageClassification.NO_PACKAGE
    assert rekognition.calls == []
    assert len(model.calls) == 1


@pytest.mark.parametrize(
    "response",
    ["not json", '{"classification":"SOMEONE_AT_DOOR"}', {"unexpected": "field"}],
)
def test_invalid_or_unsupported_nova_output_holds_as_unclear(response: object) -> None:
    detector = PackageDetector(_settings(), _Rekognition(_box_labels()), _Model(response))

    assert detector.classify(b"jpeg-crop") is PackageClassification.UNCLEAR


def test_invalid_empty_crop_fails_before_aws_clients_are_called() -> None:
    rekognition = _Rekognition(_box_labels())
    model = _Model('{"classification":"PACKAGE_PRESENT"}')
    detector = PackageDetector(_settings(), rekognition, model)

    with pytest.raises(SureSightError, match="Package crop is empty"):
        detector.classify(b"")

    assert rekognition.calls == []
    assert model.calls == []
