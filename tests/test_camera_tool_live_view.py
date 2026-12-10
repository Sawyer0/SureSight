"""Camera tool live-view link status presentation."""

from services.mcp.camera_tool_live_view import attach_live_view_link


def test_deferred_owner_notice_is_exposed_without_issuing_a_live_link() -> None:
    result: dict[str, object] = {
        "status": "LIVE_VIEW_UNAVAILABLE",
        "media_url": "https://example.invalid/frame",
    }

    attached = attach_live_view_link(result, None, notice_status="deferred")

    assert "live_view_url" not in attached
    assert attached["live_view_status"] == "NOTICE_DEFERRED"
    assert "quiet hours" in str(attached["summary"])


def test_unverified_transport_without_snapshot_has_clear_status_summary() -> None:
    result: dict[str, object] = {"status": "LIVE_TRANSPORT_UNVERIFIED"}

    attached = attach_live_view_link(result, None)

    assert attached["status"] == "LIVE_TRANSPORT_UNVERIFIED"
    assert "no recent snapshot" in str(attached["summary"])


def test_live_view_link_is_reported_separately_from_unverified_snapshot_transport() -> None:
    result: dict[str, object] = {"status": "LIVE_TRANSPORT_UNVERIFIED"}

    attached = attach_live_view_link(result, "https://app.example/live/ticket")

    assert attached["status"] == "LIVE_TRANSPORT_UNVERIFIED"
    assert attached["live_view_status"] == "AVAILABLE"
    assert attached["live_view_url"] == "https://app.example/live/ticket"


def test_live_view_link_preserves_a_failed_lens_check_summary() -> None:
    result: dict[str, object] = {
        "status": "CAMERA_CANT_SEE",
        "summary": "The camera lens appears blocked.",
    }

    attached = attach_live_view_link(result, "https://app.example/live/ticket")

    assert attached["status"] == "CAMERA_CANT_SEE"
    assert attached["summary"] == "The camera lens appears blocked."
    assert attached["live_view_status"] == "AVAILABLE"
