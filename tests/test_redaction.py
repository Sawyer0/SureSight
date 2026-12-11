"""Tests for OpenSpec distributed-tracing-and-telemetry redaction scenarios."""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from suresight_core.redaction import redact_sensitive_data


def test_nested_payload_redacts_keys_tokens_contact_data_and_signed_urls() -> None:
    payload = {
        "headers": {"authorization": "Bearer abc.def", "x": "contact a@example.com"},
        "nested": [
            {"refresh_token": "ring-secret"},
            {"signature": "signed-value"},
            "client_secret=private",
            "sig=private-signature",
            "https://bucket.example/object?X-Amz-Signature=private",
            {"raw_webhook_body": "sensitive event"},
        ],
    }

    safe = redact_sensitive_data(payload)

    assert safe["headers"]["authorization"] == "[REDACTED]"
    assert "[REDACTED]" in safe["headers"]["x"]
    assert safe["nested"][0]["refresh_token"] == "[REDACTED]"
    assert safe["nested"][1]["signature"] == "[REDACTED]"
    assert "private" not in safe["nested"][2]
    assert "private-signature" not in safe["nested"][3]
    assert "private" not in safe["nested"][4]
    assert safe["nested"][5]["raw_webhook_body"] == "[REDACTED]"


def test_langchain_messages_redact_content_and_tool_call_secrets() -> None:
    human = HumanMessage(content="My number is 212-555-1212")
    assistant = AIMessage(
        content="The user's email is person@example.com",
        tool_calls=[
            {
                "name": "ring_action",
                "args": {"refresh_token": "private", "home_id": "public-id"},
                "id": "call-1",
                "type": "tool_call",
            }
        ],
    )
    tool = ToolMessage(content="private result", tool_call_id="call-1")

    safe = redact_sensitive_data([human, assistant, tool])

    assert safe[0].content == "[REDACTED]"
    assert safe[1].content == "[REDACTED]"
    assert safe[1].tool_calls[0]["args"]["refresh_token"] == "[REDACTED]"
    assert safe[1].tool_calls[0]["args"]["home_id"] == "public-id"
    assert safe[2].content == "[REDACTED]"
