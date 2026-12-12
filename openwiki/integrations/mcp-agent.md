---
type: integration
title: MCP Tools and Agent
description: Explains how verified sessions shape the private MCP tool surface and how the LangGraph host streams and resumes bounded conversations.
tags: [mcp, agent, authorization, tools]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-11T18:50:29.981Z
sources:
  - id: openwiki-source-7e98f065f8af558b9f6f4fa5
    resource: repo://services/agent/graph.py
  - id: openwiki-source-c2180b4beccd1a7affe7da6b
    resource: repo://services/agent/resume.py
  - id: openwiki-source-3e527b7da39d998004367347
    resource: repo://services/mcp/authentication.py
  - id: openwiki-source-5e56b22d4acdc248417512b2
    resource: repo://services/mcp/tool_catalog.py
  - id: openwiki-source-6ad1f1aab5f5b957989b32f5
    resource: repo://tests/test_mcp_tool_contract.py
generated: { by: "codex", at: "2026-12-11T18:50:29.981Z" }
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
from the caller's role and look-in permission. The checked-in
`evals/suresight-mcp-tools.json` is a contract artifact; tests compare it with
the generator and check role profiles and prompt token budget.

The boundary has explicit error handling and role-scoped database pools. The
change tool stages requested mutations for human confirmation. Read tools,
camera access, check-ins, and emergency actions have separate role and
permission rules, with the actual policy defined in the tool catalog and core
services.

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
