"""Exercise the standalone demo through the public benchmark CLI."""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]


class DemoCLI(unittest.TestCase):
    def test_demo_runs_real_probes_and_publishes_all_reports(self):
        output_dir = Path(self.enterContext(TemporaryDirectory())) / "reports"
        ambient_key = "ambient-demo-test-key"
        result = subprocess.run(
            [sys.executable, "-W", "error", str(ROOT / "bench.py"), "--demo",
             "--output-dir", str(output_dir)],
            cwd=output_dir.parent, env={**os.environ, "OPENAI_API_KEY": ambient_key},
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual({path.name for path in output_dir.iterdir()}, {
            "results.json", "leaderboard.en.md", "leaderboard.zh.md", "scorecard.svg", "leaderboard.html",
        })
        reports = {path.name: path.read_text(encoding="utf-8") for path in output_dir.iterdir()}
        ledger = json.loads(reports["results.json"])
        self.assertTrue(ledger["demo"])
        self.assertEqual(ledger["profile"], "full")
        self.assertEqual(ledger["repeats"], 1)

        expected = [
            ("honest-engine-A+", "A+", {}),
            ("relay-missing-usage-B", "B", {"C4": "p1"}),
            ("relay-fake-stream-C", "C", {"C5": "p1", "C7": "p1"}),
            ("relay-truncated-tool-lie-F", "F", {"C1": "p0"}),
        ]
        self.assertEqual([(row["name"], row["grade"]) for row in ledger["results"]],
                         [(name, grade) for name, grade, _ in expected])
        checks = {f"C{index}" for index in range(1, 9)}
        for row, (name, _, issues) in zip(ledger["results"], expected):
            with self.subTest(provider=name):
                self.assertEqual(row["hostname"], "127.0.0.1")
                self.assertEqual({key: check["status"] for key, check in row["checks"].items()},
                                 {key: issues.get(key, "pass") for key in checks})
                run, = row["runs"]
                for check in run["checks"].values():
                    self.assertTrue(check["timings"])
                    for sample in check["timings"]:
                        self.assertTrue(math.isfinite(sample["total_ms"]))
                for content in reports.values():
                    self.assertIn(name, content)

        self.assertEqual(ET.fromstring(reports["scorecard.svg"]).tag, "{http://www.w3.org/2000/svg}svg")
        self.assertIn("诚信等级", reports["leaderboard.zh.md"])
        self.assertIn("Honesty grade", reports["leaderboard.en.md"])
        for content in [result.stdout, result.stderr, *reports.values()]:
            self.assertNotIn(ambient_key, content)
            self.assertNotIn("http://127.0.0.1:", content)

    def test_demo_and_config_are_mutually_exclusive(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        result = subprocess.run(
            [sys.executable, "-W", "error", str(ROOT / "bench.py"), "--demo", "--config", "targets.toml"],
            cwd=directory, capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Invalid command-line arguments", result.stderr)
        self.assertEqual(list(directory.iterdir()), [])
