"""In-memory FFmpeg decoding for Ring live and recorded camera streams."""

from __future__ import annotations

import asyncio

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.capture_contracts import WIRED_CAPTURE_TIMEOUT_SECONDS

FFMPEG_BINARY = "ffmpeg"


async def extract_video_frames(video: bytes) -> tuple[bytes, ...]:
    """Extract a small set of JPEG keyframes without writing media to disk."""
    process = await asyncio.create_subprocess_exec(
        FFMPEG_BINARY,
        "-v",
        "error",
        "-i",
        "pipe:0",
        "-vf",
        "fps=1/2,scale=1280:-1",
        "-frames:v",
        "5",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(
            process.communicate(video), timeout=WIRED_CAPTURE_TIMEOUT_SECONDS
        )
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise SureSightError(
            "DEVICE_OFFLINE", "Recorded video decoding exceeded its time limit"
        ) from error
    if process.returncode != 0:
        raise SureSightError("CAMERA_CANT_SEE", "Recorded video could not be decoded")
    return split_jpeg_stream(stdout)


def split_jpeg_stream(stream: bytes) -> tuple[bytes, ...]:
    """Split concatenated MJPEG output into complete JPEG frames."""
    frames: list[bytes] = []
    start = 0
    while True:
        image_start = stream.find(b"\xff\xd8", start)
        if image_start < 0:
            break
        image_end = stream.find(b"\xff\xd9", image_start + 2)
        if image_end < 0:
            break
        frames.append(stream[image_start : image_end + 2])
        start = image_end + 2
    return tuple(frames)


class FfmpegLiveCapture:
    """Capture frames from an explicitly supplied RTSPS stream URL.

    RTSPS transport remains assumed until verified on Ring evaluation hardware.
    URLs are supplied by the live-session layer and never included in errors or
    logs.
    """

    async def capture(
        self, stream_url: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        """Decode up to five JPEG frames in memory under the caller's timeout."""
        if not stream_url:
            raise ValueError("A live stream URL is required")
        normalized_protocol = protocol.lower()
        if normalized_protocol != "rtsps":
            raise ValueError("FfmpegLiveCapture supports RTSPS only")
        command = [FFMPEG_BINARY, "-v", "error"]
        command.extend(["-rtsp_transport", "tcp"])
        command.extend(
            [
                "-i",
                stream_url,
                "-vf",
                "fps=1,scale=1280:-1",
                "-frames:v",
                "5",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ]
        )
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
        except TimeoutError as error:
            process.kill()
            await process.wait()
            raise SureSightError(
                "DEVICE_OFFLINE", "Live camera capture exceeded its time limit"
            ) from error
        if process.returncode != 0:
            raise SureSightError("DEVICE_OFFLINE", "Live camera stream could not be decoded")
        frames = split_jpeg_stream(stdout)
        if not frames:
            raise SureSightError("DEVICE_OFFLINE", "Live camera stream produced no frames")
        return frames
