"""Privacy checks for the optional LangSmith trace anonymizer."""

from services.agent.tracing import create_agent_anonymizer


def test_agent_anonymizer_removes_tokens_images_and_contact_details() -> None:
    anonymize = create_agent_anonymizer()
    credential_value = ".".join(["abcdefgh", "ijklmnop", "qrstuvwx"])
    image_value = "A" * 256
    address = "resident" + "@" + "example.test"
    phone = "+1" + " (212) " + "555-0123"
    personal_details = "Dawan Sawyer lives at 123 main street"

    payload: dict[str, object] = {
        "message": (f"Bearer {credential_value} email {address} phone {phone} {personal_details}"),
        "image": image_value,
    }
    result: dict[str, object] = anonymize(payload)

    assert address not in str(result)
    assert phone not in str(result)
    assert credential_value not in str(result)
    assert image_value not in str(result)
    assert personal_details not in str(result)
    assert "Dawan Sawyer" not in str(result)
    assert "123 main street" not in str(result)


def test_agent_anonymizer_uses_shared_ring_and_signed_url_redaction() -> None:
    anonymize = create_agent_anonymizer()
    payload: dict[str, object] = {
        "message": (
            "client_secret=ring-secret sig=hook-signature "
            "https://bucket.example/object?X-Amz-Signature=presigned-secret "
            'raw_webhook_body={"refresh_token":"private-token"}'
        )
    }

    result = anonymize(payload)

    assert "ring-secret" not in str(result)
    assert "hook-signature" not in str(result)
    assert "presigned-secret" not in str(result)
    assert "private-token" not in str(result)
