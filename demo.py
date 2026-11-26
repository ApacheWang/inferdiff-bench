"""Serve four keyless OpenAI-compatible fixtures for the live benchmark probes."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from time import sleep


_PROVIDERS = {
    "honest": "honest-engine-A+",
    "missing-usage": "relay-missing-usage-B",
    "fake-stream": "relay-fake-stream-C",
    "truncated-tool": "relay-truncated-tool-lie-F",
}
_MODEL = "demo-chat-v1"


def _tool_call(index: int, name: str, arguments: str) -> dict:
    return {
        "index": index, "id": f"call_{index}", "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _reply(provider: str, request: dict) -> tuple[list[dict], str, int]:
    """Return the content deltas, terminal reason, and completion token count."""
    budget = request["max_tokens"]
    prompt = request["messages"][-1]["content"]
    if budget == 28:  # C1: both streams truncate the JSON, but only one claims success.
        tool = _tool_call(0, "write_config", '{"service_name":"rep')
        reason = "tool_calls" if provider == "truncated-tool" else "length"
        return [{"tool_calls": [tool]}], reason, budget
    if request.get("ignore_eos"):  # C3: fill the fixed completion budget.
        return [{"content": " ".join(str(number) for number in range(1, budget + 1))}], "length", budget
    if request.get("parallel_tool_calls"):  # C5: preserve two independent tool calls.
        tools = [_tool_call(index, "get_node_status", json.dumps({"node": node}))
                 for index, node in enumerate(("node-a", "node-b"))]
        return [{"tool_calls": tools}], "tool_calls", 22
    if budget == 48:  # C6: echo the actual multibyte substring from the prompt.
        return [{"content": prompt.partition("：")[2]}], "stop", 14
    if budget == 90:  # C7: five incremental frames, or a single buffered frame.
        text = ",".join(f"{number:02d}" for number in range(1, 26))
        parts = [text] if provider == "fake-stream" else [text[i:i + 15] for i in range(0, len(text), 15)]
        return [{"content": part} for part in parts], "stop", 50
    text = {"Reply OK.": "OK", "Reply with digits 42 only.": "42"}.get(prompt, "READY")
    return [{"content": text}], "stop", 1


def _sse(event: dict) -> bytes:
    return b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"


class _DemoHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        provider, _, route = self.path.lstrip("/").partition("/")
        if provider not in _PROVIDERS or route != "v1/chat/completions":
            self.send_error(404)
            return
        if "Authorization" in self.headers:
            self.send_error(400, "The demo endpoint accepts only anonymous requests")
            return

        try:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            parts, reason, completion_tokens = _reply(provider, request)
        except (IndexError, KeyError, TypeError, ValueError):
            self.send_error(400)
            return

        with suppress(ConnectionError):
            self._send_stream(provider, request, parts, reason, completion_tokens)

    def _send_stream(self, provider, request, parts, reason, completion_tokens):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        common = {
            "id": "chatcmpl-demo", "object": "chat.completion.chunk", "model": _MODEL,
            "system_fingerprint": "fp_demo_v1",
        }

        def chunk(delta: dict, finish: str | None = None) -> bytes:
            return _sse({**common, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

        # The buffering relay also loses the initial role on C5's parallel tool stream.
        strips_role = provider == "fake-stream" and request.get("parallel_tool_calls")
        initial = b"" if strips_role else chunk({"role": "assistant"})
        deltas = [chunk(part) for part in parts]
        tail = chunk({}, reason)
        budget = request["max_tokens"]
        if (request.get("stream_options", {}).get("include_usage")
                and not (provider == "missing-usage" and budget == 16)):
            prompt_tokens = 400 if budget == 16 and request.get("tools") else 30
            tail += _sse({**common, "choices": [], "usage": {
                "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            }})
        tail += b"data: [DONE]\n\n"

        if provider == "fake-stream" and budget == 90:
            # Give C7 enough real latency to distinguish buffering from a fast response.
            sleep(0.4)
            self.wfile.write(initial + b"".join(deltas) + tail)
            return
        if initial:
            self.wfile.write(initial)
        for index, delta in enumerate(deltas):
            if index:
                sleep(0.008)
            self.wfile.write(delta)
        self.wfile.write(tail)


@contextmanager
def demo_targets() -> Iterator[list[tuple[str, str, str]]]:
    """Yield (name, base URL, model) targets while the loopback server is live."""
    with ThreadingHTTPServer(("127.0.0.1", 0), _DemoHandler) as server:
        host, port = server.server_address
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield [(name, f"http://{host}:{port}/{provider}/v1", _MODEL)
                   for provider, name in _PROVIDERS.items()]
        finally:
            server.shutdown()
            thread.join()
