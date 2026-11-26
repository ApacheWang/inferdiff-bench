"""Keep private configuration and workstation details out of published reports."""

from html import unescape
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import quote, quote_plus, unquote

import test_bench as fixture
from bench import Target, doctor_command


ROOT = Path(__file__).resolve().parents[1]
WINDOWS_PATH = re.compile(rb"\b[a-z]:[\\/]+", re.IGNORECASE)
ACCOUNT_NAME = b"bc" + b"155"


def contains_private_text(value: bytes) -> bool:
    # NUL removal also exposes ASCII text embedded in UTF-16 files.
    value = value.replace(b"\0", b"")
    return ACCOUNT_NAME in value.lower() or WINDOWS_PATH.search(value) is not None


class RepositoryPrivacy(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git") and (ROOT / ".git").exists(), "requires a Git checkout")
    def test_repository_files_contain_no_local_windows_paths(self):
        files = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT,
        )
        for name in filter(None, files.split(b"\0")):
            self.assertFalse(contains_private_text(name), "A repository filename contains private text")
            path = ROOT / os.fsdecode(name)
            if path.is_file():
                with self.subTest(path=os.fsdecode(name)):
                    self.assertFalse(contains_private_text(path.read_bytes()), "File contains private text")


class ReportPrivacy(unittest.TestCase):
    def test_replay_placeholder_cannot_reveal_a_configured_key(self):
        key = "INFERDIFF_BENCH_BASE_URL"
        target = Target("provider", "https://example.test/v1", "example.test", None, None, key)
        self.assertIsNone(doctor_command(target, "quick", 2.0, (key,)))

    def test_configured_reports_redact_urls_paths_and_keys(self):
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), fixture.OpenAIMockHandler))
        server.liar = False
        server.first_token_delay = 0.025
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)

        directory = Path(self.enterContext(TemporaryDirectory()))
        route = "/private-tenant-route/v1"
        endpoint = f"http://127.0.0.1:{server.server_port}{route}"
        label_url = "https://label.example.test/private-label"
        encoded_url = "https://encoded.example.test/private-encoded-label"
        network_url = "//relative.example.test/private-label"
        account = ACCOUNT_NAME.decode("ascii")
        encoded_key = quote_plus("private key with spaces")
        local_path = "J" + ":\\" + "workspace\\" + ACCOUNT_NAME.decode("ascii") + "\\private-model"
        visible_name = "Visible provider"
        config = directory / "targets.toml"
        config.write_text("\n".join(
            f"[[targets]]\nname = {json.dumps(name)}\nbase_url = {json.dumps(endpoint)}\n"
            f"model = {json.dumps(model)}\napi_key_env = {json.dumps(fixture.ENV_NAME)}\n"
            for name, model in (
                (label_url, local_path),
                (quote(encoded_url, safe=""), fixture.API_KEY),
                (network_url, f"Operator {account}"),
                ("Encoded key fixture", encoded_key),
                (visible_name, "mock-model"),
            )
        ), encoding="utf-8")
        previous = directory / "previous.json"
        previous_url = "https://old.example.test/private-historical-route"
        previous.write_text(json.dumps({
            "schema_version": 1,
            "results": [{
                "id": visible_name,
                "model": previous_url,
                "grade": "C",
                "median_ttft_ms": None,
                "breached_check_ids": ["C4", "C7"],
            }],
        }), encoding="utf-8")
        reports = directory / "reports"
        result = subprocess.run(
            [sys.executable, "-W", "error", str(ROOT / "bench.py"), "--config", str(config),
             "--previous", str(previous), "--output-dir", str(reports), "--timeout", "2"],
            cwd=directory, env={**os.environ, fixture.ENV_NAME: fixture.API_KEY,
                                "USERNAME": account, "GEMINI_API_KEY": "private key with spaces"},
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({path.name for path in reports.iterdir()}, set(fixture.REPORT_FILES))
        ledger = json.loads((reports / "results.json").read_text(encoding="utf-8"))
        self.assertEqual([row["grade"] for row in ledger["results"]], ["A+"] * 5)
        matched, = (row for row in ledger["results"] if row["name"] == visible_name)
        self.assertEqual(matched["delta"]["grade_delta"], "IMPROVED: C -> A+")
        self.assertEqual(matched["delta"]["resolved_breaches"], ["C4", "C7"])
        self.assertEqual(ledger["regressions_count"], 0)

        private_values = {
            "endpoint": endpoint,
            "endpoint route": route,
            "URL embedded in label": label_url,
            "percent-encoded URL embedded in label": encoded_url,
            "scheme-relative URL embedded in label": network_url,
            "form-encoded known API key": encoded_key,
            "historical provider metadata": previous_url,
            "known API key": fixture.API_KEY,
        }
        for path in reports.iterdir():
            content = unquote(unescape(path.read_text(encoding="utf-8")))
            with self.subTest(report=path.name):
                self.assertFalse(contains_private_text(content.encode("utf-8")), "Report contains a workstation path")
            for value_type, value in private_values.items():
                with self.subTest(report=path.name, value_type=value_type):
                    self.assertFalse(value in content, "Report contains private configuration")
