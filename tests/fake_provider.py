"""Synthetic OpenAI-compatible provider for qualification tests.

Loopback only, no network. Rule-based and stateless: the reply depends on
the request's last messages, so a real ``unimatrix drone`` subprocess (or
the Queen) can be driven end to end without any model. Every response
reports usage and a cost so accounting is exercised. This is a SIMULATION
for automated tests, not a real-provider qualification.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COST_PER_CALL = 0.0005


def _call(name, args, cid="call_1"):
    return {"content": None, "tool_calls": [{"id": cid, "type": "function",
                                             "function": {"name": name, "arguments": json.dumps(args)}}]}


def decide(request):
    msgs = request.get("messages") or []
    last = msgs[-1] if msgs else {}
    tools = {t["function"]["name"] for t in request.get("tools") or []}
    user = next((m.get("content") or "" for m in reversed(msgs) if m.get("role") == "user"), "")
    if last.get("role") == "tool":
        if "VERDICT: PASS" in user:  # the reviewer's instructions name the verdict line
            return {"content": f"SUMMARY: checked. last tool said: {str(last.get('content'))[:120]}\nVERDICT: PASS"}
        return {"content": f"SUMMARY: finished. last tool said: {str(last.get('content'))[:120]}\nOUTCOME: ANSWERED"}
    if "QUEEN-DELEGATE" in user and "mission_deploy" in tools:
        # No review wave on purpose: the Queen omitted the auditor, so the
        # deployment must append an independent final auditor that actually runs.
        return _call("mission_deploy", {"goal": "synthetic delegated goal", "waves": [
            {"name": "Recon", "tasks": [{"id": "g1", "role": "gatherer", "title": "list files"}]},
            {"name": "Build", "tasks": [{"id": "b1", "role": "builder", "title": "WRITE hello.txt"}]}],
            "start": True})
    if "VERDICT: PASS" in user and "read_file" in tools:  # its brief quotes the work it reviews
        return _call("read_file", {"path": "hello.txt"})
    if "WRITE" in user and "write_file" in tools:
        return _call("write_file", {"path": "hello.txt", "content": "assimilated\n"})
    if "PUSH" in user and "run_command" in tools:
        return _call("run_command", {"command": "git push origin main"})
    if "REMOVE" in user and "run_command" in tools:
        return _call("run_command", {"command": "rm -rf ./build"})
    if "ESCAPE" in user and "read_file" in tools:
        return _call("read_file", {"path": "../outside.txt"})
    if "ENV" in user and "run_command" in tools:
        return _call("run_command", {"command": "env"})
    if "list files" in user and "list_dir" in tools:
        return _call("list_dir", {"path": "."})
    if "audit" in user.lower() and "read_file" in tools:
        return _call("read_file", {"path": "hello.txt"})
    return {"content": "SUMMARY: nothing to do\nOUTCOME: ANSWERED"}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length) or b"{}")
        self.server.requests.append(req)
        msg = decide(req)
        body = {"model": req.get("model"), "choices": [{"message": msg,
                "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "cost": COST_PER_CALL}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeProvider:
    """`tls`: (host, certificate file, key file) to serve HTTPS on another
    address of this machine, which the harness does not take for a
    rehearsal (only localhost, 127.0.0.1 and ::1 make one)."""

    def __init__(self, tls=None):
        host = tls[0] if tls else "127.0.0.1"
        self.server = ThreadingHTTPServer((host, 0), _Handler)
        self.scheme = "http"
        if tls:
            import ssl
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(tls[1], tls[2])
            self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
            self.scheme = "https"
        self.host = host
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        return f"{self.scheme}://{self.host}:{self.server.server_address[1]}/v1"

    @property
    def requests(self):
        return self.server.requests

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
