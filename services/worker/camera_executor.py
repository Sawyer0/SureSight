"""Production Ring-backed camera look executor for automated worker jobs."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

import cv2
import httpx
import numpy as np
from services.worker.camera_contracts import (
    CameraLookRequest,
    CameraLookResult,
)
from services.worker.package_watch_jobs import PackageCropResult
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token
from suresight_core.vision.bedrock_vision import BedrockVision
from suresight_core.vision.capture import capture_frames
from suresight_core.vision.capture_contracts import (
    WIRED_CAPTURE_TIMEOUT_SECONDS,
    CapturedFrames,
    CapturePower,
    CaptureRequest,
    FrameSource,
)
from suresight_core.vision.lens_check import LensOutcome, LensResult, check_frame
from suresight_core.vision.package_detection import package_change_region, package_crop_signature
from suresight_core.vision.ring_media import RingMediaSource
from suresight_core.vision.ring_watermark_mask import mask_ring_watermark_corners
from suresight_core.vision.settings import VisionSettings

logger = logging.getLogger(__name__)


class UnverifiedLiveSession:
    """Represent the missing Ring kit verification without a fake stream URL."""

    def url_for(self, device_id: str, protocol: str) -> str:
        raise SureSightError(
            "LIVE_TRANSPORT_UNVERIFIED",
            "Live RTSPS/WHEP transport has not been verified on the Ring kit",
        )


class RingCameraLookExecutor:
    """Resolve the active Ring link, capture recent media, and quality-gate analysis."""

    def __init__(
        self,
        database_url: str,
        ring_settings: RingSettings,
        vision_settings: VisionSettings,
        *,
        frame_source_factory: FrameSourceFactory | None = None,
        bedrock: BedrockVision | None = None,
        metrics: WorkerMetrics | None = None,
    ) -> None:
        self._database_url = database_url
        self._ring_settings = ring_settings
        self._vision_settings = vision_settings
        self._frame_source_factory = frame_source_factory or self._ring_source
        self._bedrock = bedrock or BedrockVision(vision_settings)
        self._metrics = metrics
        self._whep_http_client: httpx.AsyncClient | None = None
        self._whep_event_loop: asyncio.AbstractEventLoop | None = None

    def bind_whep_transport(
        self, http_client: httpx.AsyncClient, event_loop: asyncio.AbstractEventLoop
    ) -> None:
        """Bind the worker process's one HTTP client and owning event loop."""
        if self._whep_http_client is not None or self._whep_event_loop is not None:
            raise RuntimeError("WHEP transport is already bound")
        self._whep_http_client = http_client
        self._whep_event_loop = event_loop

    def look(self, request: CameraLookRequest) -> CameraLookResult:
        """Run the image fast path and OpenCV gates without persisting raw frames."""
        source = self._frame_source_factory(request)
        now = datetime.now(UTC)
        power = CapturePower.WIRED if request.power_source == "wired" else CapturePower.BATTERY
        stream_protocol = self._vision_settings.stream_protocol
        if request.event_timestamp is not None:
            captured = self._capture_event_frame(source, request)
            if captured is None:
                return CameraLookResult(
                    outcome="UNCLEAR",
                    summary="No frame associated with this Ring event was available.",
                    baseline_signature=None,
                    crop_digest=None,
                    first_frame_bbox=None,
                )
            return self._analyze(captured, request)
        capture_request = CaptureRequest(
            device_id=request.ring_device_id,
            since=now - timedelta(hours=24),
            power=power,
            stream_protocol=stream_protocol,
            live_transport_verified=self._vision_settings.live_transport_verified,
        )
        try:
            if self._whep_http_client is None or self._whep_event_loop is None:
                captured = asyncio.run(capture_frames(source, capture_request))
            else:
                capture_future = asyncio.run_coroutine_threadsafe(
                    capture_frames(source, capture_request), self._whep_event_loop
                )
                try:
                    captured = capture_future.result(timeout=WIRED_CAPTURE_TIMEOUT_SECONDS + 5)
                except concurrent.futures.TimeoutError as error:
                    capture_future.cancel()
                    raise SureSightError(
                        "DEVICE_OFFLINE", "Camera capture exceeded its process time limit"
                    ) from error
        except SureSightError as error:
            if error.code == "LIVE_TRANSPORT_UNVERIFIED":
                return CameraLookResult(
                    outcome="skipped_live_transport_unverified",
                    summary="Recent camera media was unavailable; live transport is unverified.",
                    baseline_signature=None,
                    crop_digest=None,
                    first_frame_bbox=None,
                )
            raise
        return self._analyze(captured, request)

    def _capture_event_frame(
        self, source: FrameSource, request: CameraLookRequest
    ) -> CapturedFrames | None:
        """Request only the frame at the provider event timestamp, without a fallback."""
        event_timestamp = request.event_timestamp
        if event_timestamp is None:
            raise ValueError("Event timestamp is required for an event-associated capture")
        if event_timestamp.tzinfo is None or event_timestamp.utcoffset() != timedelta(0):
            raise ValueError("Ring event timestamp must be timezone-aware UTC")
        timestamp_ms = int(event_timestamp.timestamp() * 1000)
        try:
            if self._whep_http_client is None or self._whep_event_loop is None:
                frame = asyncio.run(source.at_timestamp(request.ring_device_id, timestamp_ms))
            else:
                future = asyncio.run_coroutine_threadsafe(
                    source.at_timestamp(request.ring_device_id, timestamp_ms),
                    self._whep_event_loop,
                )
                try:
                    frame = future.result(timeout=WIRED_CAPTURE_TIMEOUT_SECONDS + 5)
                except concurrent.futures.TimeoutError as error:
                    future.cancel()
                    raise SureSightError(
                        "DEVICE_OFFLINE", "Event-associated camera frame exceeded its time limit"
                    ) from error
        except SureSightError as error:
            if error.code in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
                return None
            raise
        if frame is None:
            return None
        return CapturedFrames((frame,), "event_history", timestamp_ms)

    def capture_package_crop(self, request: CameraLookRequest) -> PackageCropResult:
        """Return one quality-gated JPEG crop for in-memory package classification."""
        source = self._frame_source_factory(request)
        if request.event_timestamp is None:
            return PackageCropResult("UNCLEAR", None, None)
        if (
            request.event_timestamp.tzinfo is None
            or request.event_timestamp.utcoffset() != timedelta(0)
        ):
            raise ValueError("Package event timestamp must be timezone-aware UTC")
        timestamp_ms = int(request.event_timestamp.timestamp() * 1000)
        try:
            if self._whep_http_client is None or self._whep_event_loop is None:
                frame = asyncio.run(source.at_timestamp(request.ring_device_id, timestamp_ms))
            else:
                future = asyncio.run_coroutine_threadsafe(
                    source.at_timestamp(request.ring_device_id, timestamp_ms), self._whep_event_loop
                )
                try:
                    frame = future.result(timeout=WIRED_CAPTURE_TIMEOUT_SECONDS + 5)
                except concurrent.futures.TimeoutError as error:
                    future.cancel()
                    raise SureSightError(
                        "DEVICE_OFFLINE", "Event-associated camera frame exceeded its time limit"
                    ) from error
        except SureSightError as error:
            if error.code in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
                return PackageCropResult("UNCLEAR", None, None)
            raise
        if frame is None:
            return PackageCropResult("UNCLEAR", None, None)
        return _package_crop_result(
            CapturedFrames((frame,), "event_history", timestamp_ms), request
        )

    def _ring_source(self, request: CameraLookRequest) -> FrameSource:
        with connect_worker_database(self._database_url) as connection:
            row = connection.execute(
                """SELECT id FROM app.ring_links
                   WHERE home_id = %s AND status = 'active'""",
                (request.home_id,),
            ).fetchone()
        if row is None or not isinstance(row[0], UUID):
            raise SureSightError("RING_LINK_BROKEN", "No active Ring link is available")
        link_id = row[0]
        client = RingClient(
            self._ring_settings,
            link_id,
            lambda requested_link: self._ring_token(requested_link, request.request_id),
        )
        return RingMediaSource(
            client,
            UnverifiedLiveSession(),
            http_client=self._whep_http_client,
            api_base_url=self._ring_settings.api_base_url,
            ice_server_url=self._vision_settings.whep_stun_url,
            ring_settings=self._ring_settings,
        )

    def _ring_token(self, link_id: UUID, request_id: str) -> str:
        with connect_worker_database(self._database_url) as connection:
            return get_ring_token(
                connection,
                link_id,
                self._ring_settings,
                request_id,
                observe_refresh_failure=(
                    None
                    if self._metrics is None
                    else self._metrics.observe_ring_token_refresh_failure
                ),
            )

    def _analyze(self, captured: CapturedFrames, request: CameraLookRequest) -> CameraLookResult:
        result: LensResult | None = None
        selected_frame: bytes | None = None
        previous_digest = request.previous_crop_digest
        for frame in captured.frames:
            analysis_frame = mask_ring_watermark_corners(frame)
            checked = check_frame(
                analysis_frame,
                baseline_signature=request.baseline_signature,
                crop_bbox=request.crop_bbox,
            )
            result = checked
            selected_frame = analysis_frame
            if checked.outcome != LensOutcome.CLEAR:
                break
            if previous_digest is not None and checked.crop_digest == previous_digest:
                continue
            break
        if result is None or selected_frame is None:
            raise SureSightError("CAMERA_CANT_SEE", "Camera capture returned no usable frame")
        if result.outcome != LensOutcome.CLEAR:
            return _lens_result(result)
        if request.question is None:
            return CameraLookResult(
                outcome="clear",
                summary="The camera view passed its quality checks.",
                baseline_signature=result.baseline_signature,
                crop_digest=result.crop_digest,
                first_frame_bbox=request.crop_bbox or (0.0, 0.0, 1.0, 1.0),
            )
        if previous_digest is not None and result.crop_digest == previous_digest:
            return CameraLookResult(
                outcome="clear_no_change",
                summary="No meaningful change was detected in the watched area.",
                baseline_signature=result.baseline_signature,
                crop_digest=result.crop_digest,
                first_frame_bbox=request.crop_bbox or (0.0, 0.0, 1.0, 1.0),
                answer=None,
            )
        if not self._vision_settings.bedrock_enabled:
            return CameraLookResult(
                outcome="UNCLEAR",
                summary="The camera view changed, but image analysis is disabled.",
                baseline_signature=result.baseline_signature,
                crop_digest=result.crop_digest,
                first_frame_bbox=request.crop_bbox or (0.0, 0.0, 1.0, 1.0),
            )
        answer = asyncio.run(self._bedrock.answer(selected_frame, request.question)).answer
        return CameraLookResult(
            outcome="completed",
            summary=answer,
            baseline_signature=result.baseline_signature,
            crop_digest=result.crop_digest,
            first_frame_bbox=request.crop_bbox or (0.0, 0.0, 1.0, 1.0),
            answer=answer,
        )


class FrameSourceFactory(Protocol):
    """Create a frame source bound to one verified camera request."""

    def __call__(self, request: CameraLookRequest) -> FrameSource: ...


def _package_crop_result(captured: CapturedFrames, request: CameraLookRequest) -> PackageCropResult:
    last_result: LensResult | None = None
    for frame in captured.frames:
        analysis_frame = mask_ring_watermark_corners(frame)
        checked = check_frame(
            analysis_frame,
            baseline_signature=request.baseline_signature,
            crop_bbox=None,
        )
        last_result = checked
        if checked.outcome != LensOutcome.CLEAR:
            return PackageCropResult(checked.outcome.value, checked.crop_digest, None)
        full_frame_signature = checked.baseline_signature
        region = package_change_region(full_frame_signature, request.package_reference_signature)
        if region is None:
            return PackageCropResult(
                "clear", checked.crop_digest, analysis_frame, full_frame_signature, True
            )
        cropped = _encode_package_crop(analysis_frame, region, checked.crop_digest)
        return PackageCropResult(
            cropped.outcome, cropped.crop_digest, cropped.frame, full_frame_signature
        )
    if last_result is None:
        return PackageCropResult("CAMERA_CANT_SEE", None, None)
    return PackageCropResult("clear_no_change", last_result.crop_digest, None)


def _encode_package_crop(
    frame: bytes,
    crop_bbox: tuple[float, float, float, float],
    digest: str | None,
) -> PackageCropResult:
    image = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return PackageCropResult("UNCLEAR", digest, None)
    height, width = image.shape[:2]
    left, top, right, bottom = crop_bbox
    crop = image[
        int(top * height) : int(bottom * height),
        int(left * width) : int(right * width),
    ]
    if crop.size == 0:
        return PackageCropResult("UNCLEAR", digest, None)
    success, encoded = cv2.imencode(".jpg", crop)
    if not success:
        return PackageCropResult("UNCLEAR", digest, None)
    crop_bytes = encoded.tobytes()
    return PackageCropResult("clear", digest, crop_bytes, package_crop_signature(crop_bytes))


def build_camera_executor(
    database_url: str,
    ring_settings: RingSettings,
    vision_settings: VisionSettings,
    metrics: WorkerMetrics | None = None,
) -> RingCameraLookExecutor:
    """Build the worker's production executor from validated settings."""
    return RingCameraLookExecutor(database_url, ring_settings, vision_settings, metrics=metrics)


def _lens_result(result: LensResult) -> CameraLookResult:
    return CameraLookResult(
        outcome=result.outcome.value,
        summary=result.outcome.value,
        baseline_signature=result.baseline_signature,
        crop_digest=result.crop_digest,
        first_frame_bbox=None,
        frame_too_dark=result.frame_too_dark,
    )
