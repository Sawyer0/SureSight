"""Tagged Ring behavior stubs and local camera frame sources for tests."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from types import FunctionType, ModuleType

import httpx
import pytest
import respx
import uvicorn
from fastapi import FastAPI


class RingVerificationTag(StrEnum):
    """Evidence level attached to each behavior used by the Ring sandbox."""

    DOC_VERIFIED = "doc-verified"
    KIT_VERIFIED = "kit-verified"
    ASSUMED = "assumed"


@dataclass(frozen=True)
class RingBehavior:
    """A behavior declaration with its explicit verification evidence."""

    tag: RingVerificationTag
    description: str


class FixtureFrameSource:
    """Deterministic implementation of the camera frame source contract."""

    def __init__(
        self,
        *,
        latest: bytes | None = None,
        event_frames: Mapping[int, bytes] | None = None,
        recorded: bytes | None = None,
        live: tuple[bytes, ...] = (),
    ) -> None:
        """Create a source containing only caller-provided in-memory frame data."""
        self._latest = latest
        self._event_frames = dict(event_frames or {})
        self._recorded = recorded
        self._live = live

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        del device_id, start, end
        return self._latest

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        del device_id, start
        return tuple(self._event_frames)

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None:
        del device_id
        return self._event_frames.get(timestamp_ms)

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None:
        del device_id, timestamp_ms
        return self._recorded

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        del device_id, protocol, timeout_seconds
        return self._live


@dataclass(frozen=True)
class RingSandbox:
    """Resources exposed while a tier-specific Ring sandbox is active."""

    state: RingSandboxState
    http: httpx.AsyncClient | None = None
    router: respx.MockRouter | None = None
    base_url: str | None = None


class RingSandboxState:
    """Track declared Ring behavior and provide resettable sandbox contexts."""

    def __init__(self) -> None:
        self._declared_behaviors: set[str] = set()
        self._behaviors: dict[str, RingBehavior] = {}

    @property
    def behaviors(self) -> Mapping[str, RingBehavior]:
        """Return an immutable snapshot of all behavior evidence tags."""
        return dict(self._behaviors)

    def tag_behavior(self, name: str, tag: RingVerificationTag, description: str) -> None:
        """Record an explicit evidence tag for a sandboxed Ring behavior."""
        if name not in self._declared_behaviors:
            raise ValueError(f"Ring behavior {name!r} must be declared before it is tagged")
        if not name.strip():
            raise ValueError("A Ring behavior name is required")
        if not description.strip():
            raise ValueError("A Ring behavior description is required")
        if name in self._behaviors:
            raise ValueError(f"Ring behavior {name!r} already has an evidence tag")
        self._behaviors[name] = RingBehavior(tag, description)

    def declare_behavior(self, name: str) -> None:
        """Register a behavior that must receive an evidence tag before sandbox exit."""
        if not name.strip():
            raise ValueError("A Ring behavior name is required")
        if name in self._declared_behaviors:
            raise ValueError(f"Ring behavior {name!r} is already declared")
        self._declared_behaviors.add(name)

    def check(self) -> None:
        """Fail when the sandbox contains an untagged or undeclared behavior."""
        missing = self._declared_behaviors - self._behaviors.keys()
        extra = self._behaviors.keys() - self._declared_behaviors
        if missing or extra or not self._declared_behaviors:
            details = ", ".join(sorted(missing or extra)) or "no behavior was declared"
            raise AssertionError(f"Ring behavior evidence is incomplete: {details}")

    def reset(self) -> None:
        """Clear per-run evidence declarations before starting another test."""
        self._declared_behaviors.clear()
        self._behaviors.clear()

    @asynccontextmanager
    async def tier1(self) -> AsyncGenerator[RingSandbox, None]:
        """Provide an isolated respx router and pinned-httpx client for Tier 1."""
        with respx.mock(assert_all_called=False) as router:
            async with httpx.AsyncClient() as client:
                yield RingSandbox(self, http=client, router=router)
        self.check()

    @asynccontextmanager
    async def tier2(self, app: FastAPI) -> AsyncGenerator[RingSandbox, None]:
        """Serve a test ASGI app on an ephemeral loopback port for Tier 2."""
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_socket.bind(("127.0.0.1", 0))
        server_socket.listen()
        server_socket.setblocking(False)
        host, port = server_socket.getsockname()
        server = uvicorn.Server(
            uvicorn.Config(app, host=host, port=port, log_level="critical", lifespan="off")
        )
        task = asyncio.create_task(server.serve(sockets=[server_socket]))
        try:
            while not server.started:
                if task.done():
                    await task
                await asyncio.sleep(0.01)
            base_url = f"http://{host}:{port}"
            async with httpx.AsyncClient(base_url=base_url) as client:
                yield RingSandbox(self, http=client, base_url=base_url)
        finally:
            server.should_exit = True
            await task
        self.check()


_RING_BEHAVIOR_MODULE_PREFIXES = (
    "ring_sandbox",
    "services.api.live_camera_",
    "services.api.routes.live_camera_",
    "services.worker.ring_",
    "suresight_core.ring",
    "suresight_core.vision.whep",
)
_RING_SUPPORT_MODULE_PREFIXES = ("suresight_core.ring.crypto",)
_TESTS_DIRECTORY = Path(__file__).resolve().parent


def references_ring_behavior(test_function: FunctionType) -> bool:
    """Find Ring/WHEP dependencies in a test and its same-module helpers."""
    return _function_references_ring_behavior(test_function, set())


def _function_references_ring_behavior(
    test_function: FunctionType, visited: set[FunctionType]
) -> bool:
    if test_function in visited:
        return False
    visited.add(test_function)
    for referenced_name in test_function.__code__.co_names:
        value = test_function.__globals__.get(referenced_name)
        if value is None:
            continue
        module_name = (
            value.__name__ if isinstance(value, ModuleType) else getattr(value, "__module__", "")
        )
        if isinstance(module_name, str) and module_name.startswith(_RING_SUPPORT_MODULE_PREFIXES):
            continue
        if isinstance(module_name, str) and module_name.startswith(_RING_BEHAVIOR_MODULE_PREFIXES):
            return True
        if (
            isinstance(value, FunctionType)
            and _is_test_helper(value)
            and _function_references_ring_behavior(value, visited)
        ):
            return True
    return False


def _is_test_helper(function: FunctionType) -> bool:
    """Allow dependency tracing through helpers defined anywhere under tests."""
    return Path(function.__code__.co_filename).resolve().is_relative_to(_TESTS_DIRECTORY)


def ring_behavior_suite(tag: RingVerificationTag) -> pytest.MarkDecorator:
    """Mark every test in a Ring behavior module with its evidence category."""
    return pytest.mark.ring_behavior(tag=tag.value)
