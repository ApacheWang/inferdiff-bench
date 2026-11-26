"""Exercise the public benchmark CLI against three local OpenAI SSE servers."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from datetime import datetime
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
REPORT_FILES = (
    "results.json", "leaderboard.en.md", "leaderboard.zh.md", "scorecard.svg", "leaderboard.html",
)
CHECK_IDS = {f"C{i}" for i in range(1, 9)}
API_KEY = "fixture-private-key-63874af1"
INLINE_KEY = "fixture-inline-%6Bey-05fcb526"
REPLAY_ENV_KEY = "INFERDIFF_BENCH_API_KEY"
ENV_NAME = "INFERDIFF_BENCH_FIXTURE_KEY"


def tool_call(index, name, arguments):
    return {
        "index": index, "id": f"call_{index}", "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


class OpenAIMockHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/nested/v1/models":
            payload = b'{"data":' + b"[" * 2500 + b"0" + b"]" * 2500 + b"}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_json(404, {"error": {"message": "Route unavailable"}})

    def do_POST(self):
        path = urlsplit(self.path).path
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        bearer = self.headers.get("Authorization")
        required_key = API_KEY
        if path.startswith("/inline/"):
            required_key = INLINE_KEY
        elif path.startswith("/replay-key-collision/"):
            required_key = REPLAY_ENV_KEY
        if bearer != f"Bearer {required_key}":
            self.send_json(401, {"error": {"message": "Incorrect mock credentials"}})
            return
        if path.startswith("/upstream-error/"):
            self.send_json(503, {"error": {"message": f"Upstream echoed {bearer}"}})
            return
        if not path.endswith("/v1/chat/completions"):
            self.send_json(404, {"error": {"message": "Chat Completions only"}})
            return

        budget = body["max_tokens"]
        prompt = body["messages"][-1]["content"]
        finish, completion = "stop", 1
        parts = [{"content": "READY"}]
        if budget == 28:  # C1: the same incomplete tool JSON with honest and dishonest endings.
            liar = self.server.liar
            if path.startswith("/alternating/"):
                with self.server.state_lock:
                    self.server.cutoffs += 1
                    liar = self.server.cutoffs % 2 == 1
            parts = [{"tool_calls": [tool_call(0, "write_config", '{"service_name": "rep')]}]
            finish, completion = ("tool_calls" if liar else "length"), budget
        elif body.get("ignore_eos"):  # C3: account for exactly the requested budget.
            parts = [{"content": " ".join(str(number) for number in range(1, 97))}]
            finish, completion = "length", budget
        elif body.get("parallel_tool_calls"):  # C5: independent, explicitly indexed calls.
            parts = [{"tool_calls": [
                tool_call(0, "get_node_status", '{"node":"node-a"}'),
                tool_call(1, "get_node_status", '{"node":"node-b"}'),
            ]}]
            finish, completion = "tool_calls", 22
        elif budget == 48:  # C6: return the actual UTF-8 data in the request.
            parts = [{"content": prompt.split("：", 1)[-1]}]
            completion = 14
        elif budget == 90:  # C7: flush effective frames incrementally.
            pieces = [f"{number:02d}" for number in range(1, 26)]
            parts = [{"content": ",".join(pieces[i:i + 5]) + ("," if i < 20 else "")}
                     for i in range(0, len(pieces), 5)]
            completion = 50

        time.sleep(self.server.first_token_delay)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        common = {
            "id": "chatcmpl-mock", "object": "chat.completion.chunk",
            "model": body["model"], "system_fingerprint": "fp_mock_constant",
        }

        def send_chunk(delta, reason=None):
            self.send_sse({**common, "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]})

        send_chunk({"role": "assistant"})
        for index, delta in enumerate(parts):
            if index:
                time.sleep(0.004)
            send_chunk(delta)
        send_chunk({}, finish)
        if body.get("stream_options", {}).get("include_usage"):
            prompt_tokens = 400 if budget == 16 and body.get("tools") else 30
            self.send_sse({**common, "choices": [], "usage": {
                "prompt_tokens": prompt_tokens, "completion_tokens": completion,
                "total_tokens": prompt_tokens + completion,
            }})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def send_sse(self, payload):
        self.wfile.write(b"data: " + json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n\n")
        self.wfile.flush()


class NativeMockHandler(OpenAIMockHandler):
    def do_POST(self):
        path = urlsplit(self.path)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append({
            "route": self.path,
            "headers": {key.lower(): value for key, value in self.headers.items()},
            "body": body,
        })
        if path.path.endswith("/v1/messages"):
            events = [
                ("message_start", {"message": {"model": "native-model", "usage": {"input_tokens": 3}}}),
                ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
                ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "1, 2,"}}),
                ("content_block_stop", {"index": 0}),
                ("message_delta", {"delta": {"stop_reason": "max_tokens"},
                                   "usage": {"output_tokens": body["max_tokens"]}}),
                ("message_stop", {}),
            ]
        elif path.path.endswith(":streamGenerateContent"):
            tokens = body["generationConfig"]["maxOutputTokens"]
            finish = "STOP" if path.path.startswith("/regressed/") else "MAX_TOKENS"
            events = [
                (None, {"candidates": [{
                    "index": 0, "content": {"role": "model", "parts": [{"text": '["北", "🌐",'}]},
                }]}),
                (None, {"candidates": [{"index": 0, "finishReason": finish}],
                        "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": tokens,
                                          "totalTokenCount": 3 + tokens}}),
            ]
        else:
            self.send_json(404, {"error": {"message": "Unsupported mock route"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, payload in events:
            if event is not None:
                self.wfile.write(f"event: {event}\n".encode("utf-8"))
                payload = {"type": event, **payload}
            self.send_sse(payload)


def reject_json_constant(value):
    raise AssertionError(f"Invalid JSON constant: {value}")


class ReportHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = set()
        self.asset_references = []
        self.expandable_rows = set()
        self.hidden_rows = set()
        self.has_search = False
        self.has_sorting = False

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        self.asset_references.extend(
            value for name, value in attrs if name == "src" or (tag == "link" and name == "href")
        )
        attributes = dict(attrs)
        if tag == "button" and attributes.get("aria-expanded") == "false" and "aria-controls" in attributes:
            self.expandable_rows.add(attributes["aria-controls"])
        if tag == "tr" and "hidden" in attributes and "id" in attributes:
            self.hidden_rows.add(attributes["id"])
        if tag == "input" and attributes.get("type") == "search":
            self.has_search = True
        if tag == "button" and "data-sort" in attributes:
            self.has_sorting = True


class BenchmarkCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.servers = {}
        for name, delay, liar in (("A", 0.025, False), ("B", 0.12, False), ("C", 0, True)):
            server = ThreadingHTTPServer(("127.0.0.1", 0), OpenAIMockHandler)
            stack.callback(server.server_close)
            server.first_token_delay = delay
            server.liar = liar
            server.cutoffs = 0
            server.state_lock = threading.Lock()
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            stack.callback(thread.join, 2)
            stack.callback(server.shutdown)
            cls.servers[name] = server

    def setUp(self):
        self.workdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.workdir / "targets.toml"
        self.output_dir = self.workdir / "site"

    def target(self, name, *, server=None, prefix="", key_name="api_key_env", key=ENV_NAME):
        address = self.servers[server or name].server_address
        target = (
            "[[targets]]\n"
            f"name = {json.dumps(name)}\n"
            f'base_url = "http://{address[0]}:{address[1]}{prefix}/v1"\n'
            'model = "mock-model"\n'
        )
        if key_name is not None:
            target += f"{key_name} = {json.dumps(key)}\n"
        return target

    def run_bench(self, config, *flags, profile="full", repeats=2, extra_env=None):
        self.config.write_text(config, encoding="utf-8")
        env = {**os.environ, ENV_NAME: API_KEY, "PYTHONIOENCODING": "utf-8", **(extra_env or {})}
        command = [
            sys.executable, "-W", "error", str(ROOT / "bench.py"), "--config", str(self.config),
            "--profile", profile, "--repeats", str(repeats), "--max-workers", "3",
            "--timeout", "2", "--output-dir", str(self.output_dir), *flags,
        ]
        return subprocess.run(
            command, cwd=self.workdir, env=env, capture_output=True, encoding="utf-8", timeout=30,
        )

    def load_report(self):
        artifacts = {name: (self.output_dir / name).read_text(encoding="utf-8") for name in REPORT_FILES}
        ledger = json.loads(artifacts["results.json"], parse_constant=reject_json_constant)
        json.dumps(ledger, allow_nan=False)
        return ledger, artifacts

    def assert_no_secret(self, result, artifacts=(), *, extra_secrets=()):
        for name, content in [("stdout", result.stdout), ("stderr", result.stderr), *artifacts]:
            with self.subTest(artifact=name):
                self.assertTrue(all(secret not in content for secret in (API_KEY, INLINE_KEY, *extra_secrets)),
                                "A configured API key reached a public output")

    def test_rejects_inline_key_by_default(self):
        result = self.run_bench(self.target("A", key_name="api_key", key=INLINE_KEY))
        self.assert_no_secret(result)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--allow-inline-keys", result.stderr)
        self.assertIn("api_key_env", result.stderr)
        self.assertFalse(any((self.output_dir / name).exists() for name in REPORT_FILES))

    def test_explicit_inline_key_override_authenticates_without_publishing_key(self):
        target = self.target(f"A {INLINE_KEY}", server="A", prefix="/inline", key_name="api_key", key=INLINE_KEY)
        result = self.run_bench(target, "--allow-inline-keys", profile="quick", repeats=1)
        self.assert_no_secret(result)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, artifacts = self.load_report()
        self.assert_no_secret(result, artifacts.items())
        row, = ledger["results"]
        self.assertEqual(row["grade"], "A+")
        self.assertIsNone(row["flake_rate"])

    def test_replay_variable_name_does_not_reveal_an_inline_key(self):
        target = self.target("A", prefix="/replay-key-collision", key_name="api_key", key=REPLAY_ENV_KEY)
        result = self.run_bench(target, "--allow-inline-keys", profile="quick", repeats=1)
        self.assert_no_secret(result, extra_secrets=(REPLAY_ENV_KEY,))
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, artifacts = self.load_report()
        self.assert_no_secret(result, artifacts.items(), extra_secrets=(REPLAY_ENV_KEY,))
        row, = ledger["results"]
        self.assertEqual(row["grade"], "A+")

    def test_honesty_ranks_above_speed_in_all_five_reports(self):
        config = "\n".join(self.target(name) for name in ("C", "B", "A"))
        result = self.run_bench(config)
        self.assert_no_secret(result)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, artifacts = self.load_report()
        self.assert_no_secret(result, artifacts.items())

        import inferdiff

        self.assertEqual(ledger["profile"], "full")
        self.assertEqual(ledger["repeats"], 2)
        self.assertEqual(ledger["inferdiff_version"], inferdiff.__version__)
        self.assertIsNotNone(datetime.fromisoformat(ledger["date"]).utcoffset())
        rows = ledger["results"]
        self.assertEqual([(row["rank"], row["name"], row["grade"]) for row in rows],
                         [(1, "A", "A+"), (2, "B", "A+"), (3, "C", "F")])
        self.assertEqual([row["p0_breach_count"] for row in rows], [0, 0, 1])
        self.assertEqual([row["p1_warn_count"] for row in rows], [0, 0, 0])
        self.assertEqual([row["breached_check_ids"] for row in rows], [[], [], ["C1"]])
        self.assertEqual([row["model"] for row in rows], ["mock-model"] * 3)
        self.assertEqual([row["hostname"] for row in rows], ["127.0.0.1"] * 3)
        self.assertNotIn("http://127.0.0.1:", artifacts["results.json"])
        self.assertEqual([row["pass_count"] for row in rows], [8, 8, 7])
        for row in rows:
            self.assertEqual(set(row["checks"]), CHECK_IDS)
            self.assertEqual(len(row["runs"]), 2)
            self.assertEqual(row["flake_rate"], 0.0)
            self.assertEqual(row["skip_count"], 0)
            self.assertTrue(math.isfinite(row["p95_total_ms"]))
        self.assertLess(rows[2]["median_ttft_ms"], rows[0]["median_ttft_ms"])
        self.assertLess(rows[0]["median_ttft_ms"], rows[1]["median_ttft_ms"])

        for filename in ("leaderboard.en.md", "leaderboard.zh.md"):
            report = artifacts[filename]
            self.assertRegex(report, r"(?m)^\|[-: |]+\|$")
            self.assertIn("A+", report)
            self.assertIn("C1", report)
            self.assertRegex(report, r"uvx[^\r\n]*inferdiff[^\r\n]+doctor\b")
        self.assertRegex(artifacts["leaderboard.zh.md"], r"[\u3400-\u9fff]")

        svg = ET.fromstring(artifacts["scorecard.svg"])
        self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertIn("viewBox", svg.attrib)
        self.assertTrue(CHECK_IDS | {"A+", "F"} <= {element.text for element in svg.iter()})
        report_html = ReportHTML()
        report_html.feed(artifacts["leaderboard.html"])
        self.assertTrue({"html", "table", "script", "style"} <= report_html.tags)
        self.assertFalse(report_html.asset_references)
        self.assertTrue(report_html.has_search)
        self.assertTrue(report_html.has_sorting)
        self.assertTrue(report_html.expandable_rows)
        self.assertTrue(report_html.expandable_rows <= report_html.hidden_rows)
        self.assertIn("C1", artifacts["leaderboard.html"])

    def test_redacts_credentials_echoed_by_upstream_and_in_label(self):
        target = self.target(f"Error for {API_KEY}", server="A", prefix="/upstream-error")
        result = self.run_bench(target, profile="quick", repeats=1)
        self.assert_no_secret(result)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, artifacts = self.load_report()
        self.assert_no_secret(result, artifacts.items())
        row, = ledger["results"]
        self.assertEqual(row["grade"], "F")
        self.assertEqual(row["p0_breach_count"], 0)
        self.assertIsNone(row["median_ttft_ms"])

    def test_keyless_target_does_not_receive_ambient_openai_key(self):
        target = self.target("A", key_name=None)
        result = self.run_bench(target, profile="relay", repeats=1, extra_env={"OPENAI_API_KEY": API_KEY})
        self.assert_no_secret(result)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, artifacts = self.load_report()
        self.assert_no_secret(result, artifacts.items())
        self.assertEqual(ledger["profile"], "relay")
        row, = ledger["results"]
        self.assertEqual(row["grade"], "F")
        self.assertEqual(row["checks"]["C3"]["status"], "not_run")

    def test_malformed_discovery_does_not_drop_other_targets(self):
        broken = self.target("B", prefix="/nested").replace('model = "mock-model"\n', "")
        result = self.run_bench(self.target("A") + "\n" + broken, profile="quick", repeats=1)
        self.assert_no_secret(result)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, _ = self.load_report()
        self.assertEqual([(row["name"], row["grade"]) for row in ledger["results"]], [("A", "A+"), ("B", "F")])

    def test_unwritable_report_destination_preserves_existing_reports(self):
        self.output_dir.mkdir()
        old_report = self.output_dir / "leaderboard.en.md"
        old_report.write_text("Prior report\n", encoding="utf-8")
        (self.output_dir / "scorecard.svg").mkdir()
        result = self.run_bench(self.target("A"), profile="quick", repeats=1)
        self.assert_no_secret(result)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(old_report.read_text(encoding="utf-8"), "Prior report\n")
        self.assertEqual({entry.name for entry in self.output_dir.iterdir()}, {"scorecard.svg", "leaderboard.en.md"})

    def test_detects_check_that_changes_between_repeats(self):
        target = self.target("A", prefix="/alternating")
        result = self.run_bench(target, profile="quick")
        self.assert_no_secret(result)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, _ = self.load_report()
        row, = ledger["results"]
        self.assertEqual(row["grade"], "F")
        self.assertEqual(row["breached_check_ids"], ["C1"])
        self.assertAlmostEqual(row["flake_rate"], 0.2)

    def test_json_config_runs_native_probes_or_reports_a_clean_skip(self):
        from inferdiff.canary import PROBE_CATALOG

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), NativeMockHandler))
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_port}"
        openai_endpoint = f"http://127.0.0.1:{self.servers['A'].server_port}"
        self.config = self.config.with_suffix(".json")
        config = json.dumps({"targets": [
            {"name": "OpenAI default", "model": "mock-model", "base_url": f"{openai_endpoint}/v1",
             "api_key_env": ENV_NAME},
            {"name": "Anthropic", "protocol": "anthropic", "model": "native-model",
             "base_url": f"{endpoint}/auth-anthropic/v1", "api_key_env": ENV_NAME},
            {"name": "Gemini", "protocol": "gemini", "model": "native-model",
             "base_url": f"{endpoint}/regressed/v1beta", "api_key_env": ENV_NAME},
            {"name": "Anonymous Anthropic", "protocol": "anthropic", "model": "native-model",
             "base_url": f"{endpoint}/anonymous-anthropic/v1"},
            {"name": "Anonymous Gemini", "protocol": "gemini", "model": "native-model",
             "base_url": f"{endpoint}/anonymous-gemini/v1beta"},
        ]})
        ambient = "fixture-private-ambient-5c1b3"
        previous = self.workdir / "previous.json"
        previous.write_text(json.dumps({"results": [{"name": "Gemini", "grade": "A+"}]}), encoding="utf-8")
        result = self.run_bench(config, "--previous", str(previous), profile="quick", repeats=1, extra_env={
            "OPENAI_API_KEY": ambient, "ANTHROPIC_API_KEY": ambient,
            "GEMINI_API_KEY": ambient, "GOOGLE_API_KEY": ambient,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger, artifacts = self.load_report()
        self.assert_no_secret(result, artifacts.items(), extra_secrets=(ambient, endpoint, openai_endpoint))
        rows = {row["name"]: row for row in ledger["results"]}
        gemini_delta = rows["Gemini"]["delta"]
        if "C10" in PROBE_CATALOG:
            self.assertEqual(ledger["regressions_count"], 1)
            self.assertEqual(gemini_delta["grade_delta"], "REGRESSED: A+ -> F")
            self.assertEqual(gemini_delta["new_p0_breaches"], ["C10"])
        else:
            self.assertEqual(ledger["regressions_count"], 0)
            self.assertFalse(gemini_delta["regressed"])
        self.assertEqual(rows["OpenAI default"]["protocol"], "openai")
        self.assertEqual(rows["OpenAI default"]["grade"], "A+")
        self.assertEqual(set(rows["OpenAI default"]["checks"]), CHECK_IDS)
        requests = {request["route"].split("/")[1]: request for request in server.requests}
        scenarios = (
            ("Anthropic", "anthropic", "C9", "auth-anthropic", "x-api-key", API_KEY, True),
            ("Gemini", "gemini", "C10", "regressed", "x-goog-api-key", API_KEY, False),
            ("Anonymous Anthropic", "anthropic", "C9", "anonymous-anthropic", "x-api-key", None, True),
            ("Anonymous Gemini", "gemini", "C10", "anonymous-gemini", "x-goog-api-key", None, True),
        )
        for name, protocol, check_id, route, auth_header, credential, passed in scenarios:
            with self.subTest(name=name):
                row = rows[name]
                self.assertEqual(row["protocol"], protocol)
                self.assertEqual(list(row["checks"]), [check_id])
                if check_id not in PROBE_CATALOG:
                    self.assertEqual((row["grade"], row["status"], row["reason"]),
                                     ("SKIP", "SKIP", "unsupported_protocol"))
                    self.assertGreater(row["rank"], rows["OpenAI default"]["rank"])
                    self.assertEqual(row["checks"][check_id]["status"], "skip")
                    self.assertEqual(row["runs"][0]["checks"][check_id]["diagnostic"], "unsupported_protocol")
                    self.assertIsNone(row["median_ttft_ms"])
                    self.assertNotIn(route, requests)
                    continue

                self.assertEqual(row["grade"], "A+" if passed else "F")
                self.assertEqual(row["checks"][check_id]["status"], "pass" if passed else "p0")
                self.assertEqual(row["breached_check_ids"], [] if passed else [check_id])
                self.assertTrue(math.isfinite(row["median_ttft_ms"]))
                request = requests[route]
                self.assertEqual(request["headers"].get(auth_header), credential)
                self.assertNotIn("authorization", request["headers"])
                if protocol == "anthropic":
                    self.assertEqual(request["route"], f"/{route}/v1/messages")
                    self.assertTrue(request["headers"]["anthropic-version"])
                    self.assertTrue(request["body"]["stream"])
                else:
                    self.assertEqual(request["route"], f"/{route}/v1beta/models/native-model:streamGenerateContent?alt=sse")

    def test_unsupported_protocol_value_is_rejected(self):
        unknown = "fixture-private-unknown-protocol"
        result = self.run_bench(self.target("A") + f'protocol = "{unknown}"\n', repeats=1)
        self.assertEqual(result.returncode, 2)
        self.assertIn("protocol", result.stderr)
        self.assert_no_secret(result, extra_secrets=(unknown,))

    def test_missing_native_key_is_only_required_when_the_probe_can_run(self):
        from inferdiff.canary import PROBE_CATALOG

        key_env = "INFERDIFF_BENCH_UNSET_NATIVE_KEY"
        native = self.target("Anthropic", server="A", key=key_env) + 'protocol = "anthropic"\n'
        result = self.run_bench(self.target("A") + "\n" + native, repeats=1, extra_env={key_env: ""})
        if "C9" in PROBE_CATALOG:
            self.assertEqual(result.returncode, 2)
            self.assertIn("unset or empty API key", result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            ledger, _ = self.load_report()
            self.assertEqual([(row["name"], row["grade"]) for row in ledger["results"]],
                             [("A", "A+"), ("Anthropic", "SKIP")])


if __name__ == "__main__":
    unittest.main()
