"""Read-only command-line inspection for LangGraph checkpoints."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, cast

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from services.agent.settings import InspectSettings, InspectSettingsError

from suresight_core.redaction import redact_sensitive_data


def _arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect one LangGraph checkpoint thread.")
    parser.add_argument("thread_id", help="LangGraph thread identifier")
    parser.add_argument("--reveal", action="store_true", help="Display unredacted checkpoint data")
    parser.add_argument("--reason", help="Required audit reason when using --reveal")
    return parser.parse_args(argv)


def audit_reveal(thread_id: str, reason: str) -> None:
    event = {
        "event": "checkpoint_inspection_reveal",
        "os_user": getpass.getuser(),
        "thread_id": thread_id,
        "reason": reason,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    logging.getLogger("suresight.agent.inspect").info(json.dumps(event, sort_keys=True))


def _json_value(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _json_value(value.model_dump())
    if hasattr(value, "dict") and callable(value.dict):
        return _json_value(value.dict())
    if isinstance(value, Mapping):
        mapping = cast(Mapping[Any, Any], value)
        return {str(key): _json_value(item) for key, item in mapping.items()}
    if isinstance(value, (list, tuple)):
        sequence = cast(Sequence[Any], value)
        return [_json_value(item) for item in sequence]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def summarize_checkpoint_state(channel_values: Mapping[str, Any]) -> dict[str, object]:
    summary: dict[str, object] = {"keys": sorted(str(key) for key in channel_values)}
    for key, value in channel_values.items():
        if key == "__interrupt__":
            continue
        if isinstance(value, (list, tuple)):
            sequence = cast(Sequence[Any], value)
            summary[str(key)] = {"type": "list", "count": len(sequence)}
        elif isinstance(value, Mapping):
            mapping = cast(Mapping[Any, Any], value)
            summary[str(key)] = {
                "type": "object",
                "keys": sorted(str(part) for part in mapping),
            }
        else:
            summary[str(key)] = {"type": type(value).__name__}
    messages = channel_values.get("messages")
    if isinstance(messages, (list, tuple)):
        summary["message_count"] = len(cast(Sequence[Any], messages))
    return summary


def summarize_interrupts(channel_values: Mapping[str, Any]) -> list[object]:
    raw = channel_values.get("__interrupt__", ())
    if not isinstance(raw, (list, tuple)):
        raw = (raw,)
    interrupts = cast(Sequence[Any], raw)
    found: list[object] = []
    for item in interrupts:
        item_value = getattr(item, "value", item)
        if isinstance(item_value, Mapping):
            interrupt_value = cast(Mapping[str, Any], item_value)
            selected: dict[str, object] = {
                name: interrupt_value[name]
                for name in ("elicitation_id", "id", "name")
                if name in interrupt_value
            }
            found.append(selected or {"type": type(item).__name__})
        else:
            found.append({"type": type(item).__name__})
    return found


async def inspect_checkpoint(
    thread_id: str, database_url: str, reveal: bool
) -> dict[str, object] | None:
    async with AsyncConnectionPool[AsyncConnection[DictRow]](
        conninfo=database_url,
        min_size=1,
        max_size=1,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
        open=False,
    ) as pool:
        await pool.wait()
        saver = AsyncPostgresSaver(pool)
        checkpoint_tuple = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        if checkpoint_tuple is None:
            return None

        checkpoint = checkpoint_tuple.checkpoint
        channel_values = cast(Mapping[str, Any], checkpoint.get("channel_values", {}))
        state = _json_value(channel_values)
        if not reveal:
            state = redact_sensitive_data(state)
        output: dict[str, object] = {
            "thread_id": thread_id,
            "checkpoint_id": checkpoint.get("id"),
            "checkpoint_metadata": _json_value(checkpoint_tuple.metadata),
            "state_summary": summarize_checkpoint_state(channel_values),
            "pending_interrupts": summarize_interrupts(channel_values),
            "state": state,
            "resume_command_template": (
                "Command(resume={'responses': {"
                "'<elicitation_id>': {'action': '<accept|decline|cancel>'}}})"
            ),
        }
        if not reveal:
            return redact_sensitive_data(output)
        return output


async def run_cli(args: argparse.Namespace) -> int:
    if args.reveal and not InspectSettings.reveal_allowed():
        print("--reveal requires SURESIGHT_INSPECT_ALLOW_REVEAL=1", file=sys.stderr)
        return 2
    if args.reveal and (args.reason is None or not args.reason.strip()):
        print("--reveal requires --reason", file=sys.stderr)
        return 2

    settings = InspectSettings.load()
    if args.reveal:
        audit_reveal(args.thread_id, args.reason)
    result = await inspect_checkpoint(args.thread_id, settings.database_url, args.reveal)
    if result is None:
        print(f"No checkpoint found for thread {args.thread_id!r}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        exit_code = asyncio.run(run_cli(_arguments()))
    except InspectSettingsError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from error
    except Exception as error:
        print(f"Checkpoint inspection failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1) from error
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
