"""Allow-listed before-snapshot fields for reversible target changes."""

from __future__ import annotations

RESTORABLE_FIELDS: dict[str, set[str]] = {
    "homes": {
        "media_sharing_enabled",
        "media_photos_enabled",
        "media_clips_enabled",
        "away_until",
        "away_note",
        "look_in_paused",
        "package_wait_hours",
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
        "role",
        "invite_status",
        "is_person_at_home",
        "can_look_in",
        "channels",
        "quiet_hours",
    },
    "devices": {
        "checks_enabled",
        "human_event_check_enabled",
        "human_event_check_notify_member_ids",
        "vehicle_event_check_enabled",
        "vehicle_event_check_notify_member_ids",
    },
    "watches": {
        "device_id",
        "created_by_member_id",
        "created_by_role",
        "created_by_is_person_at_home",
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
        "requested_by_role",
        "requested_by_is_person_at_home",
        "confirmation_id",
        "status",
        "object_key",
        "expires_at",
    },
}

RESTORABLE_TABLES = frozenset(RESTORABLE_FIELDS)
