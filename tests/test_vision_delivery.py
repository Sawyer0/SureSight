"""Delivery and privacy contracts for camera vision adapters."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import cast
from uuid import UUID

import pytest
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import ValidationError

from suresight_core.domain.errors import SureSightError
from suresight_core.vision import bedrock_vision as bedrock_module
from suresight_core.vision.bedrock_vision import BedrockVision
from suresight_core.vision.media_store import MediaStore, S3MediaClient
from suresight_core.vision.settings import VisionSettings


class Message:
    """Minimal LangChain message-shaped response for adapter tests."""

    def __init__(self, content: str) -> None:
        self.content = content


class RecordingModel:
    """Record requests and return a fixed safe answer."""

    def __init__(self, answer: str = "The porch area is visible.") -> None:
        self.request: list[BaseMessage] | None = None
        self.answer = answer

    async def ainvoke(self, input: list[BaseMessage]) -> object:
        self.request = input
        return Message(self.answer)


class RecordingS3:
    """Record S3 writes and presigning arguments."""

    def __init__(self) -> None:
        self.put: dict[str, object] | None = None
        self.presign: tuple[str, Mapping[str, str], int] | None = None

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        self.put = kwargs
        return {}

    def generate_presigned_url(
        self,
        ClientMethod: str,
        *,
        Params: Mapping[str, str],
        ExpiresIn: int,
    ) -> str:
        self.presign = (ClientMethod, Params, ExpiresIn)
        return "https://media.example/signed"


@pytest.mark.asyncio
async def test_bedrock_requires_explicit_enablement() -> None:
    model = RecordingModel()
    vision = BedrockVision(VisionSettings(), model)
    with pytest.raises(SureSightError, match="disabled"):
        await vision.answer(b"frame", "What is visible?")
    assert model.request is None


@pytest.mark.asyncio
async def test_bedrock_uses_base64_and_non_biometric_guardrails() -> None:
    model = RecordingModel()
    vision = BedrockVision(
        VisionSettings(
            bedrock_enabled=True,
            bedrock_model_id="test-model",
            aws_region="us-east-1",
        ),
        model,
    )
    result = await vision.answer(b"fixture-frame", "What is visible?")
    assert result.answer == "The porch area is visible."
    assert model.request is not None
    assert isinstance(model.request[0], SystemMessage)
    assert "Never identify" in str(model.request[0].content)
    assert "infer occupancy or routines" in str(model.request[0].content)
    assert "PRESENT, NOT_PRESENT, or UNCLEAR" in str(model.request[0].content)
    assert isinstance(model.request[1], HumanMessage)
    image = model.request[1].content
    assert isinstance(image, list)
    image_blocks = cast(list[object], image)
    assert isinstance(image_blocks[1], dict)
    block = cast(Mapping[str, object], image_blocks[1])
    source = block.get("source")
    assert isinstance(source, dict)
    source_fields = cast(Mapping[str, object], source)
    assert source_fields.get("data") == base64.b64encode(b"fixture-frame").decode("ascii")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        "That is Jane Doe.",
        "They come by every morning as part of a routine.",
        "The home is occupied.",
        "That person is an intruder.",
        "There is a security threat.",
        "This is an emergency; call 911.",
    ],
)
async def test_vision_rejects_unsafe_identity_and_security_claims(answer: str) -> None:
    """OpenSpec task 3.3: reject identity, routine, occupancy, and security claims."""
    vision = BedrockVision(
        VisionSettings(
            bedrock_enabled=True,
            bedrock_model_id="test-model",
            aws_region="us-east-1",
        ),
        RecordingModel(answer),
    )

    result = await vision.answer(b"fixture-frame", "What is visible?")

    assert result.answer == "UNCLEAR"


@pytest.mark.asyncio
async def test_vision_rejects_answers_above_the_bounded_response_limit() -> None:
    """OpenSpec task 3.3: camera answers stay within the declared response bound."""
    vision = BedrockVision(
        VisionSettings(
            bedrock_enabled=True,
            bedrock_model_id="test-model",
            aws_region="us-east-1",
        ),
        RecordingModel("x" * 2001),
    )

    with pytest.raises(ValidationError):
        await vision.answer(b"fixture-frame", "What is visible?")


@pytest.mark.asyncio
async def test_bedrock_builds_converse_model_from_explicit_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = RecordingModel()
    initialized: dict[str, object] = {}

    def build_model(**kwargs: object) -> RecordingModel:
        initialized.update(kwargs)
        return model

    monkeypatch.setattr(bedrock_module, "ChatBedrockConverse", build_model)
    vision = BedrockVision(
        VisionSettings(
            bedrock_enabled=True,
            bedrock_model_id="test-model",
            aws_region="us-east-1",
        )
    )

    answer = await vision.answer(b"fixture-frame", "What is visible?")

    assert answer.answer == "The porch area is visible."
    assert initialized == {
        "model": "test-model",
        "region_name": "us-east-1",
        "temperature": 0,
        "max_tokens": 512,
    }


def test_media_upload_is_scoped_tagged_and_expires_in_ten_minutes() -> None:
    client: S3MediaClient = RecordingS3()
    home_id = UUID("00000000-0000-4000-8000-000000000001")
    media = MediaStore(client, "camera-media").store_for_delivery(home_id, b"jpeg-frame")
    recorder = client
    assert isinstance(recorder, RecordingS3)
    assert recorder.put is not None
    assert recorder.put["Bucket"] == "camera-media"
    assert str(home_id) in str(recorder.put["Key"])
    assert recorder.put["Body"] == b"jpeg-frame"
    assert recorder.put["Tagging"] == "retention_days=30"
    assert recorder.presign is not None
    assert recorder.presign[2] == 600
    assert media.url == "https://media.example/signed"
    assert media.expires_at.tzinfo is not None


def test_media_store_rejects_empty_frame_before_s3_write() -> None:
    client: S3MediaClient = RecordingS3()
    with pytest.raises(ValueError, match="empty camera frame"):
        MediaStore(client, "camera-media").store_for_delivery(
            UUID("00000000-0000-4000-8000-000000000001"), b""
        )
    recorder = client
    assert isinstance(recorder, RecordingS3)
    assert recorder.put is None


def test_media_store_rejects_retention_that_disagrees_with_bucket_policy() -> None:
    with pytest.raises(ValueError, match="30-day lifecycle"):
        MediaStore(RecordingS3(), "camera-media", retention_days=29)
