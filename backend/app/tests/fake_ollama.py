"""A stand-in Ollama server on a free port, so the free model layer can be tested for real."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer


class FakeOllama:
    def __init__(self, reply: Callable[[dict], str], *, model: str = "gemma3:1b") -> None:
        self.requests: list[dict] = []
        # Questions whether an answer responds to its question, and the verdict to give.
        self.compared: list[dict] = []
        self.on_topic = True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def _send(self, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                details = {"parameter_size": "999.89M", "quantization_level": "Q4_K_M"}
                entry = {"name": model, "size": 815_319_791, "details": details}
                self._send({"version": "0.40.0", "models": [entry] if "tags" in self.path else []})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if self.path.endswith("/show"):
                    self._send(
                        {
                            "capabilities": ["completion"],
                            "model_info": {"gemma3.context_length": 32768},
                        }
                    )
                    return
                asked = body["messages"][-1]["content"]
                if '"responds_to_question"' in asked:
                    outer.compared.append(json.loads(asked))
                    content = json.dumps({"responds_to_question": outer.on_topic})
                else:
                    outer.requests.append(body)
                    content = reply(body)
                self._send(
                    {
                        "message": {"content": content},
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": 500,
                        "eval_count": 50,
                    }
                )

        class Server(ThreadingHTTPServer):
            def server_bind(self) -> None:
                # Without the reverse DNS lookup of the original, which can take 30 seconds.
                TCPServer.server_bind(self)
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        self._server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def grounded_reply(text: str) -> Callable[[dict], str]:
    """Answer with ``text`` in the shape AgentOS asks for, quoting itself as evidence."""

    def reply(body: dict) -> str:
        packet, _end = json.JSONDecoder().raw_decode(body["messages"][-1]["content"])
        results = [
            {"criterion": item, "status": "PASS", "evidence_refs": [f"output:{text[:40]}"]}
            for item in packet["child_task"]["acceptance_criteria"]
        ]
        answer = {"answer": text, "criteria_results": results}
        if "quotes" in packet["output_contract"]["reply_with_json_like"]:
            answer["quotes"] = real_quotes(packet)
        return json.dumps(answer)

    return reply


def real_quotes(packet: dict) -> list[dict[str, str]]:
    """One line of real code from the files that the worker was given."""
    for item in packet.get("relevant_files") or []:
        for line in item["excerpt"].splitlines():
            if line.startswith(("def ", "class ")) and len(line) >= 12:
                return [{"path": item["path"], "code": line}]
    return []


def patch_reply(path: str, old: str, new: str) -> Callable[[dict], str]:
    """Propose this change where a change is asked for, and explain with a quote elsewhere."""

    def reply(body: dict) -> str:
        packet, _end = json.JSONDecoder().raw_decode(body["messages"][-1]["content"])
        if "edits" in packet["output_contract"]["reply_with_json_like"]:
            edit = {"path": path, "old_text": old, "new_text": new}
            return json.dumps({"summary": "The change.", "edits": [edit]})
        return grounded_reply(f"{path} defines add, which returns the sum.")(body)

    return reply
