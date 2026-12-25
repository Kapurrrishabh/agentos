"""The list of slash commands. Help, completion and the docs check all read from here."""

from __future__ import annotations

import shlex
from dataclasses import dataclass


@dataclass(frozen=True)
class SlashCommand:
    name: str
    usage: str
    summary: str
    group: str


COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand(
        "/plan",
        "[--workflow <id>] [--new] <objective>",
        "Break an objective into tasks",
        "Work",
    ),
    SlashCommand(
        "/run",
        "[agent] [task] [--scope src/,tests/] [--senior] [--mock]",
        "Run the next task: free models first, a senior agent where needed",
        "Work",
    ),
    SlashCommand("/scope", "<task> <paths>", "Say which files a task may change", "Work"),
    SlashCommand(
        "/resume",
        "<task|session>",
        "Continue interrupted work, or correct a change that was not accepted",
        "Work",
    ),
    SlashCommand("/pause", "<task>", "Pause a running task", "Work"),
    SlashCommand("/cancel", "<task|worker>", "Cancel a task or worker", "Work"),
    SlashCommand("/replan", "[task]", "Plan a request another way after a step failed", "Work"),
    SlashCommand(
        "/files",
        "sort|rename|aside|undo <folder> [--by month] [--only '*.pdf'] [--to 'Trip {n}']",
        "Sort or rename files in a folder of yours, after you have seen the list",
        "Work",
    ),
    SlashCommand("/workflow", "[id|description|save|discard]", "List or design workflows", "Work"),
    SlashCommand("/diff", "[proposal]", "Show the changes in a proposal", "Review"),
    SlashCommand("/verify", "[proposal]", "Run a proposal's checks again", "Review"),
    SlashCommand("/quality", "[proposal]", "Show what was checked, and against what", "Review"),
    SlashCommand(
        "/approve",
        "<proposal|request> [--accept-unverified] [--yes]",
        "Approve a proposal",
        "Review",
    ),
    SlashCommand(
        "/deny",
        "<proposal|request> [what is wrong]",
        "Reject a proposal or request",
        "Review",
    ),
    SlashCommand(
        "/apply", "<proposal> [--allow-protected] [--yes]", "Merge an approved proposal", "Review"
    ),
    SlashCommand("/status", "", "Show the project overview", "Inspect"),
    SlashCommand("/tasks", "[--all]", "List tasks", "Inspect"),
    SlashCommand("/dag", "", "Show tasks and what they wait for", "Inspect"),
    SlashCommand("/sessions", "", "List agent sessions", "Inspect"),
    SlashCommand("/team", "", "Summarize workers", "Inspect"),
    SlashCommand("/workers", "", "List workers", "Inspect"),
    SlashCommand("/worker", "<worker>", "Show one worker", "Inspect"),
    SlashCommand("/logs", "<worker>", "Show a worker's history", "Inspect"),
    SlashCommand("/messages", "", "List messages between sessions", "Inspect"),
    SlashCommand("/queue", "", "Show queued and active model runs", "Inspect"),
    SlashCommand("/usage", "", "Show token usage", "Inspect"),
    SlashCommand("/cost", "", "Same as /usage", "Inspect"),
    SlashCommand("/graph", "", "Show the project graph state", "Inspect"),
    SlashCommand("/memory", "", "Show memory proposals and updates", "Inspect"),
    SlashCommand("/connect", "[provider]", "Connect a provider with your key", "Settings"),
    SlashCommand(
        "/allow",
        "<provider> [models] [--senior] [--withdraw]",
        "Allow models that your free plan covers",
        "Settings",
    ),
    SlashCommand("/providers", "", "List providers", "Settings"),
    SlashCommand("/models", "", "List inference models", "Settings"),
    SlashCommand("/agents", "[on|off <name>]", "Show agents, or switch one on or off", "Settings"),
    SlashCommand("/tools", "", "Summarize available tools", "Settings"),
    SlashCommand("/permission", "[mode]", "Show or set what agents may do", "Settings"),
    SlashCommand("/mode", "[mode]", "Show or set model routing", "Settings"),
    SlashCommand("/routing", "[task]", "Explain model routing", "Settings"),
    SlashCommand("/reasoning", "[profile] [--confirm]", "Show or set reasoning depth", "Settings"),
    SlashCommand("/help", "[command]", "Show this help", "Session"),
    SlashCommand("/compact", "", "Shorten this session's input history", "Session"),
    SlashCommand("/clear", "", "Clear the screen", "Session"),
    SlashCommand("/exit", "", "Leave AgentOS", "Session"),
)

GROUPS: tuple[str, ...] = ("Work", "Review", "Inspect", "Settings", "Session")
SLASH_COMMANDS: tuple[str, ...] = tuple(command.name for command in COMMANDS)
COMMANDS_BY_NAME: dict[str, SlashCommand] = {command.name: command for command in COMMANDS}


class UsageError(ValueError):
    """The command was typed with missing or unknown arguments."""


def parse_arguments(
    text: str, *, flags: tuple[str, ...] = (), options: tuple[str, ...] = ()
) -> tuple[list[str], set[str], dict[str, str]]:
    """Split arguments into positions, flags and ``--option value`` pairs, in any order."""
    positions: list[str] = []
    seen: set[str] = set()
    values: dict[str, str] = {}
    try:
        # Folders with spaces need quotes. Elsewhere an apostrophe is just part of a word.
        words = shlex.split(text) if "--scope" in text else text.split()
    except ValueError:
        words = text.split()
    tokens = iter(words)
    for token in tokens:
        name, equals, inline = token.partition("=")
        if token in flags:
            seen.add(token)
        elif name in options:
            value = inline if equals else next(tokens, "")
            if not value or value.startswith("--"):
                raise UsageError(f"{name} needs a value.")
            values[name] = value
        elif token.startswith("--"):
            raise UsageError(f"Unknown option {token}.")
        else:
            positions.append(token)
    return positions, seen, values
