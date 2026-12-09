"""Construct only providers whose configuration is complete."""

from __future__ import annotations

from collections.abc import Mapping

from suresight_core.channels.aws_sms_provider import AwsSmsProvider
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.channels.resend_provider import ResendEmailProvider
from suresight_core.channels.web_push_provider import WebPushProvider


def configured_providers(
    settings: DeliveryProviderSettings,
) -> Mapping[Channel, NotificationProvider]:
    """Return only configured adapters; the router logs and skips absent channels."""
    providers: dict[Channel, NotificationProvider] = {}
    if settings.email_provider == "resend":
        providers["email"] = ResendEmailProvider(settings)
    if settings.text_enabled:
        providers["text"] = AwsSmsProvider(settings)
    if all(
        value is not None
        for value in (
            settings.vapid_public_key,
            settings.vapid_private_key_pem,
            settings.vapid_subject,
        )
    ):
        providers["push"] = WebPushProvider(settings)
    return providers
