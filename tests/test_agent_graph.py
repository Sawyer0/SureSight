"""Focused safety and assembly checks for the LangGraph agent host."""

import pytest
from langchain_aws import ChatBedrockConverse
from langgraph.checkpoint.memory import InMemorySaver
from services.agent.cards import CameraLookCard
from services.agent.graph import (
    ACTIVITY_POLICY,
    create_agent_graph,
    create_chat_model,
    is_transient_error,
)
from services.agent.safety import enforce_card_safety
from services.agent.settings import Settings

from support_keys import SureSightTestKeys


def test_chat_model_requires_explicit_bedrock_configuration(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    settings = _settings(
        suresight_test_keys.text("agent-graph-session"), bedrock_model_id=None, aws_region=None
    )

    with pytest.raises(ValueError, match="BEDROCK_MODEL_ID"):
        create_chat_model(settings)


def test_chat_model_uses_configured_region_and_model(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    settings = _settings(
        suresight_test_keys.text("agent-graph-session"),
        bedrock_model_id="test-model",
        aws_region="us-east-1",
    )

    model = create_chat_model(settings)

    assert isinstance(model, ChatBedrockConverse)
    assert model.model == "test-model"
    assert model.region_name == "us-east-1"


def test_graph_uses_in_memory_checkpointer_and_compiles_without_aws_call(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    settings = _settings(
        suresight_test_keys.text("agent-graph-session"),
        bedrock_model_id="test-model",
        aws_region="us-east-1",
    )

    graph = create_agent_graph(settings, [], InMemorySaver())

    assert callable(graph.astream)
    assert callable(graph.ainvoke)


def test_activity_policy_keeps_provider_sensor_and_visual_facts_separate() -> None:
    """OpenSpec home-activity-timeline / Summarize activity without linking identities."""
    assert "Ring-reported events, SureSight sensor transitions, and visual checks distinct" in (
        ACTIVITY_POLICY
    )
    assert "no matching records were found" in ACTIVITY_POLICY
    assert "do not infer that nothing happened" in ACTIVITY_POLICY
    assert "name the camera and time" in ACTIVITY_POLICY
    assert "Never link people or" in ACTIVITY_POLICY
    assert "vehicles across cameras" in ACTIVITY_POLICY
    assert "infer identity or occupancy" in ACTIVITY_POLICY


def test_unsafe_camera_text_is_rewritten_and_media_link_removed() -> None:
    card = CameraLookCard(
        kind="camera_look",
        message="I called 911 and that is Jane Doe.",
        status="unclear",
        media_url="https://media.example.test/short-lived",
    )

    safe = enforce_card_safety(card)

    assert "I called 911" not in safe.message
    assert safe.message.startswith("I can’t provide that claim")
    assert safe.media_url is None


def test_person_identification_removes_attached_media_link() -> None:
    card = CameraLookCard(
        kind="camera_look",
        message="That is Jane Doe.",
        status="unclear",
        media_url="https://media.example.test/short-lived",
    )

    safe = enforce_card_safety(card)

    assert isinstance(safe, CameraLookCard)
    assert safe.message.startswith("I can’t provide that claim")
    assert safe.media_url is None


def test_camera_copy_can_give_emergency_disclaimer_without_claiming_dispatch() -> None:
    card = CameraLookCard(
        kind="camera_look",
        message="SureSight does not call 911. Call 911 now if you need immediate help.",
        status="clear",
    )

    assert enforce_card_safety(card) is card


def test_transient_error_classification_uses_provider_status() -> None:
    class ProviderFailure(Exception):
        def __init__(self, status: int) -> None:
            self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}

    assert is_transient_error(TimeoutError())
    assert is_transient_error(ProviderFailure(503))
    assert is_transient_error(ProviderFailure(429))
    assert not is_transient_error(ProviderFailure(400))
    assert not is_transient_error(ValueError("invalid input"))


def _settings(signing_key: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql://unused",
        "database_url_direct": "postgresql://unused-direct",
        "internal_token": "x" * 32,
        "mcp_url": "http://mcp.invalid",
        "SURESIGHT_MCP_SESSION_SIGNING_KEY": signing_key,
        "bedrock_model_id": "test-model",
        "aws_region": "us-east-1",
    }
    values.update(overrides)
    return Settings.model_validate(values)
