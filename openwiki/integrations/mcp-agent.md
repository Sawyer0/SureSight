---
type: integration
title: MCP Tools and Agent
description: Explains how verified sessions shape the private MCP tool surface and how the LangGraph host streams and resumes bounded conversations.
tags: [mcp, agent, authorization, tools]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T02:36:22.277Z
sources:
  - id: openwiki-source-7e98f065f8af558b9f6f4fa5
    resource: repo://services/agent/graph.py
  - id: openwiki-source-c2180b4beccd1a7affe7da6b
    resource: repo://services/agent/resume.py
  - id: openwiki-source-3e527b7da39d998004367347
    resource: repo://services/mcp/authentication.py
  - id: openwiki-source-592ab84076454b2e59a1d880
    resource: repo://services/mcp/camera_tool_access.py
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
generated: { by: "codex", at: "2026-12-14T02:36:22.277Z" }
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

`services/mcp/tool_catalog.py` defines three read tools: `home_read`,
`media_get`, and `camera_check`. The catalog exposes them to the holder and
system-agent profiles; verified identity, look-in permission, and current
membership are enforced at the boundary and by the owning tool. The checked-in
`evals/suresight-mcp-tools.json` records the generated contract, and
`evals/mcp_tool_matrix.py` compares it with the catalog.

The boundary has explicit error handling and role-scoped database pools. The
V1 MCP surface is read-only; account and camera settings are managed through
their dedicated application routes.

The bounded `home_read` events view merges Ring-reported event facts, Alexa
virtual-sensor transitions, and camera job records in time order. It omits
provider identifiers and media. Agent instructions require activity summaries
to name the source and camera or sensor where available, identify missing
history, and keep each camera's visual result separate without linking people
or vehicles across cameras. If no retained records match, the agent says that
no matching records were found instead of claiming that no activity occurred.
Multi-camera answers name each camera and its check time independently. Live
camera access remains scoped to an authorized selected camera.

## Agent conversations and resume

`services/agent/graph.py` builds a LangGraph agent for a verified turn. It uses
the configured Bedrock Converse model, bounds model and tool calls, retries
transient failures, and trims conversation history. Image blocks are removed
before messages remain in durable history. Model policy directs the assistant
to use verified tools and prevents it from claiming emergency dispatch,
identifying people, or bypassing the explicit change approval flow.

The chat route streams structured events to the API client. When a tool
requires holder confirmation, the graph can interrupt and checkpoint its
thread. The API or worker resumes the checkpoint after persisted confirmation
state changes. MCP remains read-only; changes use the app's explicit
confirmation flow.

## Tests and contract

`tests/test_mcp_tool_contract.py` validates tool order, role gating, schemas,
and the checked-in generated contract. `tests/test_authz.py` exercises signed
identity and membership enforcement. `tests/test_agent_chat.py` covers
conversation streaming, while `tests/test_agent_resume.py` checks resume
authentication and state/action matching.

See [Persistence and Authorization](../architecture/persistence.md) for token
and role details.
