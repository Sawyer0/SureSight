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
