# ADR 0002: ACP Transport and Native Codex SDK

## Status

Accepted

## Context

Antigravity and GitHub Copilot expose ACP-based CLI integrations, while OpenAI Codex exposes a native Python SDK over the local app-server protocol.

## Decision

Antigravity and Copilot share one stdlib ACP subprocess transport. Provider adapters remain thin and provider-specific. Codex uses `AsyncCodex` directly and remains separate from ACP.

## Permissions

ACP permission requests are denied or cancelled by AgentOS by default. The CLI never supplies allow-all, yolo, or unrestricted permission flags.

## Quota

Provider usage is reported only from official CLI output or SDK turn usage. Per-turn token usage is not converted into remaining subscription quota.
