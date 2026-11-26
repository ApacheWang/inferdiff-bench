"""Check the generated leaderboard's offline controls and copy data."""

import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser

from render import _html, _markdown


class LeaderboardHTML(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.tags = []
        self.script = ""
        self.in_script = False
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "script":
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.script += data


class LeaderboardTest(unittest.TestCase):
    def setUp(self):
        self.ledger = {
            "date": "2026-01-01T00:00:00+00:00",
            "inferdiff_version": "0.1.1",
            "profile": "quick",
            "repeats": 1,
            "max_workers": 4,
            "timeout": 2.0,
            "results": [{
                "rank": 1,
                "name": '中转 | <服务> [甲] "乙"',
                "hostname": "example.test",
                "model": "模型`一`",
                "grade": "B",
                "p0_breach_count": 0,
                "p1_warn_count": 1,
                "pass_count": 4,
                "skip_count": 0,
                "not_run_count": 3,
                "median_ttft_ms": 1.2,
                "p95_total_ms": 2.3,
                "flake_rate": None,
                "breached_check_ids": ["C4"],
                "checks": {"C4": {"status": "p1", "p1_count": 1}},
            }],
        }

    def test_offline_controls_and_bilingual_copy_data(self):
        html = _html(self.ledger)
        page = LeaderboardHTML(html)
        chips = {attrs["data-filter"]: attrs["aria-pressed"]
                 for tag, attrs in page.tags if tag == "button" and "data-filter" in attrs}
        self.assertEqual(chips, {"all": "true", "honest": "false", "breached": "false"})
        self.assertIn("Copy Markdown Table", html)
        for name in ("Grade", "Pass Rate", "Effective TTFT (ms)"):
            self.assertRegex(html, rf'data-sort="number"[^>]*>{re.escape(name)}</button>')
        self.assertIn('<td data-value="0.8">80.0%</td>', html)
        self.assertFalse(any("src" in attrs or (tag == "link" and "href" in attrs) for tag, attrs in page.tags))

        row, = (attrs for tag, attrs in page.tags if tag == "tr" and attrs.get("class") == "result")
        self.assertEqual(row["data-breached"], "true")
        headers = {attrs["value"]: attrs["data-heading"]
                   for tag, attrs in page.tags if tag == "option" and "data-heading" in attrs}
        for language, heading in (("en", "Pass Rate"), ("zh", "通过率")):
            table = _markdown(self.ledger, chinese=language == "zh")
            self.assertIn(heading, headers[language])
            self.assertIn(headers[language] + "\n", table)
            self.assertIn(row["data-markdown"] + "\n", table)
        self.assertIn(r'中转 &#124; &lt;服务&gt; \[甲\] "乙"', row["data-markdown"])

    def test_demo_reports_link_to_repeatable_demo_command(self):
        self.ledger["demo"] = True
        for report in (_html(self.ledger), _markdown(self.ledger, chinese=False), _markdown(self.ledger, chinese=True)):
            self.assertIn("python bench.py --demo --profile quick", report)

    def test_inline_script_passes_node_syntax_check(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is needed to syntax-check the inline script")
        script = LeaderboardHTML(_html(self.ledger)).script
        self.assertTrue(script.strip())
        check = subprocess.run([node, "--check", "-"], input=script, encoding="utf-8", capture_output=True, timeout=10)
        self.assertEqual(check.returncode, 0, check.stderr)


if __name__ == "__main__":
    unittest.main()
