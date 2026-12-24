"""A stand-in coding agent: a real process that speaks the Agent Client Protocol on stdio."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPT = r'''
import json, os, sys, time, uuid
plan = json.load(open(PLAN))
cwd = os.getcwd()
SID = uuid.uuid4().hex
def send(o): sys.stdout.write(json.dumps({"jsonrpc": "2.0", **o}) + "\n"); sys.stdout.flush()
def reply_to(m, result): send({"id": m["id"], "result": result})
def log(entry):
    with open(plan["log"], "a") as f: f.write(json.dumps(entry) + "\n")
def update(u): send({"method": "session/update", "params": {"sessionId": SID, "update": u}})
log({"argv": sys.argv[1:], "cwd": cwd, "env": sorted(os.environ)})
if "--version" in sys.argv: print("fake 1.0"); sys.exit(0)
if sys.argv[1:2] == ["usage"]: print(json.dumps(plan.get("usage", "?"))); sys.exit(0)
next_id = 1000
def ask(tool_call):
    global next_id
    next_id += 1
    send({"id": next_id, "method": "session/request_permission", "params": {
        "sessionId": SID, "toolCall": tool_call, "options": [
            {"optionId": "go-always", "kind": "allow_always", "name": "Always"},
            {"optionId": "go-once", "kind": "allow_once", "name": "Once"},
            {"optionId": "no", "kind": "reject_once", "name": "No"}]}})
    while True:
        reply = json.loads(sys.stdin.readline())
        if reply.get("id") == next_id:
            log({"permission": tool_call.get("title"), "answer": reply["result"]["outcome"]})
            return reply["result"]["outcome"].get("optionId") == "go-once"
for line in sys.stdin:
    m = json.loads(line); method = m.get("method")
    if method == "initialize": reply_to(m, {"protocolVersion": 1})
    elif method == "session/new":
        log({"mcp": m["params"].get("mcpServers")})
        levels = [{"value": v, "name": v} for v in ("low", "medium", "high")]
        option = {"id": "thought_level", "category": "thought_level", "type": "select",
                  "currentValue": "high", "options": levels}
        reply_to(m, {"sessionId": SID, "configOptions": [option]})
    elif method == "session/set_config_option":
        log({"option": {k: v for k, v in m["params"].items() if k != "sessionId"}})
        reply_to(m, {"configOptions": []})
    elif method == "session/prompt":
        text = m["params"]["prompt"][0]["text"]
        log({"prompt": text})
        turn = plan["turns"].pop(0) if plan["turns"] else {"say": "Nothing to do."}
        if turn.get("sleep"): 
            open(plan["log"] + ".sleeping", "w").close(); time.sleep(turn["sleep"])
        for call in turn.get("ask", []):
            call = json.loads(json.dumps(call).replace("{cwd}", cwd))
            allowed = ask(call["toolCall"])
            if not allowed and turn.get("gives_up"):
                # What Copilot does: a refusal ends the whole turn.
                last = "" if turn.get("silent") else "Info: Operation cancelled by user"
                turn = {"say": last, "stop": turn["gives_up"]}
                break
            if allowed and "write" in call:
                target = os.path.join(cwd, call["write"][0])
                os.makedirs(os.path.dirname(target), exist_ok=True)
                open(target, "w").write(call["write"][1])
        for path, body in turn.get("write", {}).items():
            target = os.path.join(cwd, path); os.makedirs(os.path.dirname(target), exist_ok=True)
            open(target, "w").write(body)
            update({"sessionUpdate": "tool_call", "kind": "edit", "title": "Edit " + path})
        for command in turn.get("shell", []): os.system(command)
        text = turn.get("say", "Done.").replace("{cwd}", cwd)
        # Tests say "Plan." where the words do not matter. AgentOS refuses an answer that is so
        # empty, so it gets a few more. ``raw`` sends exactly what the test wrote.
        if 0 < len(text.split()) < 3 and text.replace(".", "").replace(" ", "").isalpha():
            text += "" if turn.get("raw") else " That is about calc.py."
        said = {"type": "text", "text": text}
        update({"sessionUpdate": "agent_message_chunk", "content": said})
        json.dump(plan, open(PLAN, "w"))
        usage = {"inputTokens": 900, "outputTokens": 100, "totalTokens": 1000}
        reply_to(m, {"stopReason": turn.get("stop", "end_turn"), "usage": usage})
'''


def install_fake_agent(folder: Path, name: str, turns: list[dict]) -> Path:
    """Create an executable called ``name`` that plays back ``turns``. Returns its log file."""
    import json

    folder.mkdir(parents=True, exist_ok=True)
    plan = folder / f"{name}-plan.json"
    log = folder / f"{name}-log.jsonl"
    plan.write_text(json.dumps({"turns": turns, "log": str(log)}), encoding="utf-8")
    script = folder / f"{name}.py"
    script.write_text(f"PLAN = {str(plan)!r}\n{SCRIPT}", encoding="utf-8")
    launcher = folder / name
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    return log


def read_log(log: Path, key: str) -> list:
    import json

    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [entry[key] for entry in entries if key in entry]
