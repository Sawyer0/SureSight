"""Feature-gated Bedrock vision calls with privacy-focused image prompts."""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from typing import Protocol, cast

from langchain_aws import ChatBedrockConverse
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.settings import VisionSettings

NON_BIOMETRIC_SYSTEM_PROMPT = (
    "Describe only visible, non-identifying scene details relevant to the user's "
    "question. Never identify or describe a person's identity, infer who someone is, "
    "label anyone as an intruder, infer occupancy or routines, link people or vehicles "
    "across cameras, or make security or emergency claims. Ring event subtypes are "
    "routing hints, not visual evidence. For a configured person or vehicle visibility "
    "check, answer with exactly one of PRESENT, NOT_PRESENT, or UNCLEAR. "
    "If the image is unclear, say that it is unclear."
)
_UNSAFE_SCENE_ANSWER = re.compile(
    r"\b(intruder|trespasser|security\s+threat|emergency|call\s+911|routine|usually|"
    r"regularly|occupancy|occupied|unoccupied|same\s+(person|vehicle)|identity|"
    r"identified\s+as|is\s+(someone|anyone)\s+(home|inside)|nobody\s+is\s+home)\b",
    re.IGNORECASE,
)
_PERSON_NAME_ANSWER = re.compile(
    r"\b(?:(?i:that|this)'s|(?i:that|this|he|she|they)\s+(?:is|are)|"
    r"(?i:this|that)\s+person\s+is|(?:the person|name|identity)\s+is)\s+"
    r"[A-Z][a-z]+(?:[ '-][A-Z]?[a-z]+)?\b"
)


class BedrockChatModel(Protocol):
    """Typed subset of ChatBedrockConverse used by the vision adapter."""

    async def ainvoke(self, input: list[BaseMessage]) -> object:
        """Return a LangChain message for the supplied Converse messages."""
        ...


class VisionAnswer(BaseModel):
    """User-safe answer produced from one quality-gated camera frame."""

    model_config = ConfigDict(frozen=True)

    answer: str = Field(min_length=1, max_length=2000)


class BedrockVision:
    """Send an in-memory frame to ChatBedrockConverse when the feature is enabled."""

    def __init__(self, settings: VisionSettings, model: BedrockChatModel | None = None) -> None:
        self._settings = settings
        self._model = model or _create_chat_model(settings)

    async def answer(self, frame: bytes, question: str) -> VisionAnswer:
        """Ask about a frame without persisting it or enabling biometric analysis."""
        if not self._settings.bedrock_enabled:
            raise SureSightError("NOT_ALLOWED", "Camera vision analysis is disabled")
        if not frame:
            raise SureSightError("VALIDATION", "Camera frame is empty")
        if not question.strip():
            raise SureSightError("VALIDATION", "Camera question is required")
        model = self._model
        if model is None:
            raise RuntimeError("Enabled Bedrock vision has no ChatBedrockConverse model")
        encoded_frame = base64.b64encode(frame).decode("ascii")
        response = await model.ainvoke(
            [
                SystemMessage(content=NON_BIOMETRIC_SYSTEM_PROMPT),
                HumanMessage(
                    content=[
                        {"type": "text", "text": question},
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": encoded_frame,
                            },
                        },
                    ]
                ),
            ]
        )
        answer = _message_text(response)
        if _UNSAFE_SCENE_ANSWER.search(answer) or _PERSON_NAME_ANSWER.search(answer):
            return VisionAnswer(answer="UNCLEAR")
        return VisionAnswer(answer=answer)


def _create_chat_model(settings: VisionSettings) -> BedrockChatModel | None:
    """Build the configured Converse model without making a network request."""
    if not settings.bedrock_enabled:
        return None
    model_id = settings.bedrock_model_id
    region = settings.aws_region
    if model_id is None or region is None:
        raise ValueError("Enabled Bedrock vision requires a model ID and AWS region")
    return cast(
        BedrockChatModel,
        ChatBedrockConverse(
            model=model_id,
            region_name=region,
            temperature=0,
            max_tokens=512,
        ),
    )


def _message_text(response: object) -> str:
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        content_items = cast(list[object], content)
        text_parts: list[str] = []
        for part in content_items:
            if not isinstance(part, Mapping):
                continue
            fields = cast(Mapping[str, object], part)
            value = fields.get("text")
            if isinstance(value, str):
                text_parts.append(value)
        if text_parts:
            return "\n".join(text_parts)
    raise RuntimeError("ChatBedrockConverse returned no text content")
