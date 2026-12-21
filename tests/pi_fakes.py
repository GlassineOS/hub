# SPDX-License-Identifier: GPL-2.0-or-later
"""A model server that makes the tool calls a test says, and the hub's tool server in miniature, for running the real pi
against its bridge without a model or a network."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Fake:
    def __init__(self):
        self.steps: list = []  # each a (tool, arguments), or a text that ends the turn
        self.requests: list = []  # what the model was sent
        self.tool_calls: list = []  # what reached the tool server, with its Authorization header
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body: bytes, kind: str):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send_response(405)
                self.end_headers()

            def do_DELETE(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/mcp":
                    return self.mcp(body)
                self.model(body)

            def mcp(self, message):
                if "id" not in message:
                    self.send_response(202)
                    self.end_headers()
                    return
                method = message["method"]
                if method == "initialize":
                    result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}},
                              "serverInfo": {"name": "fake", "version": "1"}}
                elif method == "tools/list":
                    result = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}}
                                        for n in ("get_pr", "merge_pr")]}
                elif method == "tools/call":
                    fake.tool_calls.append((message["params"]["name"], self.headers.get("Authorization")))
                    result = {"content": [{"type": "text", "text": "done"}]}
                else:
                    return self._send(json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                                  "error": {"code": -32601, "message": "no"}}).encode(), "application/json")
                self._send(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode(), "application/json")

            def model(self, body):
                fake.requests.append(body)
                done = sum(m["role"] == "assistant" for m in body["messages"])
                step = fake.steps[done] if done < len(fake.steps) else "finished"
                if isinstance(step, str):
                    delta, why = {"role": "assistant", "content": step}, "stop"
                else:
                    delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": f"call_{done}", "type": "function",
                                                                  "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}
                    why = "tool_calls"
                chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                          {"choices": [{"index": 0, "delta": {}, "finish_reason": why}],
                           "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}]
                out = "".join(f"data: {json.dumps({'id': 'x', 'object': 'chat.completion.chunk', 'model': 'm', **c})}\n\n" for c in chunks)
                self._send((out + "data: [DONE]\n\n").encode(), "text/event-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def results(self) -> list[str]:
        """What each tool call gave back, as the model saw it in its last request."""
        last = self.requests[-1]["messages"]
        return [m["content"] if isinstance(m["content"], str) else "".join(b.get("text", "") for b in m["content"])
                for m in last if m["role"] == "tool"]

    def agent_dir(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "models.json").write_text(json.dumps({"providers": {"fake": {
            "baseUrl": f"{self.url}/v1", "api": "openai-completions", "apiKey": "none",
            "models": [{"id": "m", "cost": {"input": 1, "output": 1, "cacheRead": 0, "cacheWrite": 0}}]}}}))
        return folder

    def close(self):
        self.server.shutdown()
