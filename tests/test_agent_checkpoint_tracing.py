"""OpenSpec queryable-observability checkpoint span contract tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator, Sequence
from contextlib import contextmanager
from typing import Any, cast

import pytest
from langgraph.checkpoint.base import Checkpoint, CheckpointTuple
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from services.agent import checkpointer
from services.agent.checkpointer import TracedAsyncPostgresSaver


@pytest.mark.asyncio
async def test_checkpoint_read_write_and_list_operations_create_named_spans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    span_names: list[str] = []

    @contextmanager
    def capture_span(name: str, *, instrumentation_name: str) -> Generator[object, None, None]:
        assert instrumentation_name == "suresight.agent"
        span_names.append(name)
        yield object()

    async def get_tuple(
        self: AsyncPostgresSaver, config: dict[str, Any]
    ) -> CheckpointTuple | None:
        del self, config
        return None

    async def put(
        self: AsyncPostgresSaver,
        config: dict[str, Any],
        checkpoint: dict[str, Any],
        metadata: dict[str, Any],
        new_versions: dict[str, Any],
    ) -> dict[str, Any]:
        del self, checkpoint, metadata, new_versions
        return config

    async def put_writes(
        self: AsyncPostgresSaver,
        config: dict[str, Any],
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        del self, config, writes, task_id, task_path

    async def alist(
        self: AsyncPostgresSaver,
        config: dict[str, Any] | None,
        **kwargs: Any,
    ) -> AsyncIterator[CheckpointTuple]:
        if config is None:
            yield cast(CheckpointTuple, None)
        del self, kwargs

    monkeypatch.setattr(checkpointer, "traced_span", capture_span)
    monkeypatch.setattr(AsyncPostgresSaver, "aget_tuple", get_tuple)
    monkeypatch.setattr(AsyncPostgresSaver, "aput", put)
    monkeypatch.setattr(AsyncPostgresSaver, "aput_writes", put_writes)
    monkeypatch.setattr(AsyncPostgresSaver, "alist", alist)
    saver = object.__new__(TracedAsyncPostgresSaver)

    assert await saver.aget_tuple({}) is None
    assert await saver.aput({}, cast(Checkpoint, {}), {}, {}) == {}
    await saver.aput_writes({}, [], "task")
    async for _ in saver.alist({}):
        raise AssertionError("the fake checkpointer must not return checkpoints")

    assert span_names == [
        "agent.checkpoint.read",
        "agent.checkpoint.write",
        "agent.checkpoint.write_tasks",
        "agent.checkpoint.list",
    ]
