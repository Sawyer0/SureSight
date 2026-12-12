"""LangGraph checkpoint spans correlated with inbound agent requests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, override

from langchain_core.runnables.config import RunnableConfig
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from suresight_core.telemetry import traced_span


class TracedAsyncPostgresSaver(AsyncPostgresSaver):
    """Add logical read/write spans around LangGraph's parameterized SQL calls."""

    @override
    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        with traced_span("agent.checkpoint.read", instrumentation_name="suresight.agent"):
            return await super().aget_tuple(config)

    @override
    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        with traced_span("agent.checkpoint.write", instrumentation_name="suresight.agent"):
            return await super().aput(config, checkpoint, metadata, new_versions)

    @override
    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        with traced_span("agent.checkpoint.write_tasks", instrumentation_name="suresight.agent"):
            await super().aput_writes(config, writes, task_id, task_path)

    @override
    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        with traced_span("agent.checkpoint.list", instrumentation_name="suresight.agent"):
            async for item in super().alist(config, filter=filter, before=before, limit=limit):
                yield item
