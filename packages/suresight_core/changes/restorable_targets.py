"""Allow-listed before-snapshot fields for reversible target changes."""

from __future__ import annotations

RESTORABLE_FIELDS: dict[str, set[str]] = {
    "homes": {
        "checkin_days",
        "checkins_enabled",
        "checkin_time_local",
        "checkin_channel",
        "checkin_wait_minutes",
        "media_sharing_enabled",
        "media_photos_enabled",
        "media_clips_enabled",
        "away_until",
        "away_note",
        "look_in_paused",
        "nightly_sweep_enabled",
        "nightly_sweep_time_local",
        "nightly_sweep_notify_member_ids",
        "storm_check_enabled",
        "storm_check_notify_member_ids",
        "zip_code",
        "weather_latitude",
        "weather_longitude",
        "weather_location_source",
        "weather_location_geoid",
        "weather_location_county_geoid",
    },
    "members": {
        "gets",
        "escalation_rank",
        "role",
        "invite_status",
        "can_look_in",
        "channels",
        "quiet_hours",
    },
    "devices": {"checks_enabled"},
    "watches": {
        "device_id",
        "created_by_member_id",
        "question",
        "crop_bbox",
        "last_crop_digest",
        "one_time",
        "status",
        "expires_at",
        "last_checked_at",
        "at_times",
        "every_minutes",
        "notify_member_ids",
    },
    "member_invitations": {"member_id", "contact", "token_hash", "status", "expires_at"},
    "data_exports": {
        "requested_by_member_id",
        "confirmation_id",
        "status",
        "object_key",
        "expires_at",
    },
}

RESTORABLE_TABLES = frozenset(RESTORABLE_FIELDS)
