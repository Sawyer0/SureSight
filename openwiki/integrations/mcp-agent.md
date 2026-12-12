---
type: integration
title: MCP Tools and Agent
description: Explains how verified sessions shape the private MCP tool surface and how the LangGraph host streams and resumes bounded conversations.
tags: [mcp, agent, authorization, tools]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-3377292727df1cd0c7a0db51
    resource: repo://evals/mcp_tool_matrix.py
  - id: openwiki-source-009f32fbf966287aa8dcadc4
    resource: repo://packages/suresight_core/changes/contracts.py
  - id: openwiki-source-7e98f065f8af558b9f6f4fa5
    resource: repo://services/agent/graph.py
  - id: openwiki-source-c2180b4beccd1a7affe7da6b
    resource: repo://services/agent/resume.py
  - id: openwiki-source-3e527b7da39d998004367347
    resource: repo://services/mcp/authentication.py
  - id: openwiki-source-ffafcb952e10f05c97d13199
    resource: repo://services/mcp/home_read_views.py
  - id: openwiki-source-5e56b22d4acdc248417512b2
    resource: repo://services/mcp/tool_catalog.py
  - id: openwiki-source-bd72dcac436b26fa2ca0e315
    resource: repo://tests/test_agent_chat.py
  - id: openwiki-source-3a0f491b5fae43b35476e08a
    resource: repo://tests/test_agent_graph.py
  - id: openwiki-source-f951c531fdf6a2453046b311
    resource: repo://tests/test_agent_mcp_tools.py
  - id: openwiki-source-b54af5c0884a215ef306f091
    resource: repo://tests/test_mcp_home_read.py
  - id: openwiki-source-6ad1f1aab5f5b957989b32f5
    resource: repo://tests/test_mcp_tool_contract.py
generated: { by: "codex", at: "2026-12-12T16:36:57.048Z" }
---

# MCP Tools and Agent

The agent is a conversational host, while the MCP service is the deterministic
application boundary. The agent receives a client turn through the API, lists
tools from MCP using a signed short-lived session, and invokes those tools for
household reads or actions. Role checks and durable state changes are enforced
by Python and Postgres, not by model arguments.

## MCP authentication and tool surface

`services/mcp/authentication.py` verifies the bearer session on tool listing
and every tool call. Member sessions are rechecked against the current
membership record. Caller identity fields supplied as tool arguments are
rejected. The middleware stores verified claims in the FastMCP context and
selects a database pool for the invoked tool.

`services/mcp/tool_catalog.py` defines a stable catalog of seven named tools:
`home_read`, `media_get`, `change`, `message_send`, `check_in_act`,
`emergency_act`, and `camera_check`. The exposed set and schemas are generated
from the caller's access level, look-in permission, and independent
person-at-home flag. This supports one access level per membership with
person-at-home capabilities layered on top. The checked-in
`evals/suresight-mcp-tools.json` records the role, look-in, and resident
permission combinations; `evals/mcp_tool_matrix.py` and tests compare the
contract against the generator and check profile behavior and prompt token
budget.

The boundary has explicit error handling and role-scoped database pools. The
change tool stages requested mutations for human confirmation. Read tools,
camera access, check-ins, and emergency actions have separate role and
permission rules, with the actual policy defined in the tool catalog and core
services.

The bounded `home_read` events view merges Ring-reported event facts, Alexa
virtual-sensor transitions, and camera job records in time order. It omits
provider identifiers and media. Agent instructions require activity summaries
to name the source and camera or sensor where available, identify missing
history, and keep each camera's visual result separate without linking people
or vehicles across cameras. If no retained records match, the agent says that
no matching records were found instead of claiming that no activity occurred.
Multi-camera answers name each camera and its check time independently. Camera
event-check preferences are configured through the approval-gated change flow
and remain subject to camera look-in consent.

## Agent conversations and resume

`services/agent/graph.py` builds a LangGraph agent for a verified turn. It uses
the configured Bedrock Converse model, bounds model and tool calls, retries
transient failures, and trims conversation history. Image blocks are removed
before messages remain in durable history. Model policy directs the assistant
to use verified tools and prevents it from claiming emergency dispatch,
identifying people, or bypassing the explicit change approval flow.

The chat route streams structured events to the API client. When a tool
requires confirmation, the graph can interrupt and checkpoint its thread. The
private `/internal/resume` route validates the terminal confirmation state,
checks an internal credential, mints fresh session claims, reloads MCP tools,
and resumes the graph with the user's accept, decline, or cancel response.

## Tests and contract

`tests/test_mcp_tool_contract.py` validates tool order, role gating, schemas,
and the checked-in generated contract. `tests/test_authz.py` exercises signed
identity and membership enforcement. `tests/test_agent_chat.py` covers
conversation streaming, while `tests/test_agent_resume.py` checks resume
authentication and state/action matching.

See [Persistence and Authorization](../architecture/persistence.md) for token
and role details, and [Verified Change Approval](../workflows/change-approval.md)
for the mutation lifecycle.
