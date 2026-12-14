"""OpenSpec: package-waiting / Apply package-look resource and quality gates."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest
from langchain_core.messages import BaseMessage

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.package_detection import (
    PackageClassification,
    PackageDetector,
    package_change_qualifies,
    package_change_region,
)
from suresight_core.vision.settings import VisionSettings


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


def test_package_classifier_sends_changed_crop_to_structured_nova_classification() -> None:
    image = b"jpeg-crop"
    model = _Model('{"classification":"PACKAGE_PRESENT"}')
    detector = PackageDetector(_settings(), model)

    result = detector.classify(image)

    assert result is PackageClassification.PACKAGE_PRESENT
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


def test_package_classifier_has_no_rekognition_prefilter() -> None:
    model = _Model(json.dumps({"classification": "NO_PACKAGE"}))
    detector = PackageDetector(_settings(), model)

    result = detector.classify(b"jpeg-crop")

    assert result is PackageClassification.NO_PACKAGE
    assert len(model.calls) == 1


def test_package_change_gate_requires_a_localized_object_sized_diff() -> None:
    """OpenSpec package-waiting / Require package-area change before classification."""
    baseline = np.full((64, 64), 100, dtype=np.uint8)
    localized = baseline.copy()
    localized[20:40, 20:40] = 220
    lighting_shift = np.full((64, 64), 115, dtype=np.uint8)
    scattered_noise = baseline.copy()
    scattered_noise[::8, ::8] = 220

    assert package_change_qualifies(localized.tobytes(), baseline.tobytes()) is True
    region = package_change_region(localized.tobytes(), baseline.tobytes())
    assert region is not None
    assert region[0] < 20 / 64 and region[1] < 20 / 64
    assert region[2] > 40 / 64 and region[3] > 40 / 64
    assert package_change_qualifies(lighting_shift.tobytes(), baseline.tobytes()) is False
    assert package_change_qualifies(scattered_noise.tobytes(), baseline.tobytes()) is False
    assert package_change_qualifies(baseline.tobytes(), None) is False
    assert package_change_region(baseline.tobytes(), None) is None


def test_package_change_gate_rejects_diffs_outside_object_size_edges() -> None:
    """OpenSpec package-waiting / Require package-area change before classification."""
    baseline = np.zeros((64, 64), dtype=np.uint8)
    edge_touching_object = baseline.copy()
    edge_touching_object[:12, :12] = 200
    too_small = baseline.copy()
    too_small[10:12, 10:12] = 200
    too_large = baseline.copy()
    too_large[4:54, 4:54] = 200

    assert package_change_qualifies(edge_touching_object.tobytes(), baseline.tobytes()) is True
    assert package_change_qualifies(too_small.tobytes(), baseline.tobytes()) is False
    assert package_change_qualifies(too_large.tobytes(), baseline.tobytes()) is False
    assert package_change_region(too_small.tobytes(), baseline.tobytes()) is None
    assert package_change_region(too_large.tobytes(), baseline.tobytes()) is None


@pytest.mark.parametrize(
    "response",
    ["not json", '{"classification":"SOMEONE_AT_DOOR"}', {"unexpected": "field"}],
)
def test_invalid_or_unsupported_nova_output_holds_as_unclear(response: object) -> None:
    detector = PackageDetector(_settings(), _Model(response))

    assert detector.classify(b"jpeg-crop") is PackageClassification.UNCLEAR


def test_invalid_empty_crop_fails_before_aws_clients_are_called() -> None:
    model = _Model('{"classification":"PACKAGE_PRESENT"}')
    detector = PackageDetector(_settings(), model)

    with pytest.raises(SureSightError, match="Package crop is empty"):
        detector.classify(b"")

    assert model.calls == []
