"""Role-specific message types advertised by the SureSight MCP contract."""

from suresight_core.authz.session_tokens import SessionRole

MESSAGE_TYPES_BY_ROLE: dict[SessionRole, tuple[str, ...]] = {
    "holder": ("link_ring", "relink_ring", "accept_role", "verify_channel", "setup_nudge"),
    "manager": ("accept_role", "verify_channel", "setup_nudge"),
    "system_agent": (
        "link_ring",
        "relink_ring",
        "accept_role",
        "verify_channel",
        "setup_nudge",
        "trial_ending",
        "payment_failed",
        "ring_link_lapsed",
        "weekly_report",
        "camera_problem_fyi",
        "change_applied",
    ),
}
