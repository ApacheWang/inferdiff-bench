"""Check the generated leaderboard's offline controls and copy data."""

import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
import xml.etree.ElementTree as ET

from render import _html, _markdown, _svg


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

    def test_historical_trends_match_bilingual_copy_table(self):
        self.ledger["regressions_count"] = 2
        template = self.ledger["results"][0]
        trends = [
            ("REGRESSED: A+ -> B", 19, True, "REGRESSED"),
            ("IMPROVED: C -> B", -24, False, "IMPROVED"),
            ("UNCHANGED", 0, False, "UNCHANGED"),
            ("NEW", None, False, "NEW"),
            ("UNCHANGED", None, True, "REGRESSED"),
        ]
        self.ledger["results"] = [
            {**template, "rank": index, "name": f"Target {index}", "delta": {
                "grade_delta": grade, "ttft_delta_ms": ttft, "regressed": regressed,
                "new_breaches": [], "resolved_breaches": [],
            }}
            for index, (grade, ttft, regressed, _) in enumerate(trends, 1)
        ]
        html = _html(self.ledger)
        page = LeaderboardHTML(html)
        chip, = (attrs for tag, attrs in page.tags if tag == "button" and attrs.get("data-filter") == "regressions")
        self.assertEqual(chip["aria-pressed"], "false")
        self.assertIn(">Regressions</button>", html)
        rows = [attrs for tag, attrs in page.tags if tag == "tr" and attrs.get("class") == "result"]
        self.assertEqual([row["data-regressed"] for row in rows], ["true", "false", "false", "false", "true"])
        for (_, ttft, _, state), row in zip(trends, rows):
            self.assertIn(f'class="trend {state.lower()}">{state}</span>', html)
            self.assertIn(f"{state} · {ttft:+d} ms" if ttft is not None else state, row["data-markdown"])

        copy, = (attrs for tag, attrs in page.tags if tag == "select" and attrs.get("id") == "markdown-language")
        headers = {attrs["value"]: attrs["data-heading"]
                   for tag, attrs in page.tags if tag == "option" and "data-heading" in attrs}
        for language, heading in (("en", "Trend"), ("zh", "变化")):
            table = _markdown(self.ledger, chinese=language == "zh")
            self.assertIn(f"| {heading} |", headers[language])
            self.assertIn("\n".join([headers[language], copy["data-separator"],
                                     *(row["data-markdown"] for row in rows)]) + "\n", table)

    def test_native_protocol_checks_appear_in_reports(self):
        original = self.ledger["results"][0]
        self.ledger["results"].extend((
            {**original, "rank": 2, "name": "Anthropic target", "protocol": "anthropic", "grade": "A+",
             "pass_count": 1, "skip_count": 0, "not_run_count": 0, "p1_warn_count": 0,
             "breached_check_ids": [], "checks": {"C9": {"status": "pass", "pass_count": 1}}},
            {**original, "rank": 3, "name": "Gemini target", "protocol": "gemini", "grade": "SKIP",
             "status": "SKIP", "reason": "unsupported_protocol", "pass_count": 0, "skip_count": 1,
             "not_run_count": 0, "p1_warn_count": 0, "breached_check_ids": [],
             "checks": {"C10": {"status": "skip", "skip_count": 1, "diagnostic": "unsupported_protocol"}}},
        ))
        html = _html(self.ledger)
        self.assertIn('<td data-value="1.0">100.0%</td>', html)
        self.assertIn(">SKIP</span>", html)
        self.assertIn("C10", html)
        self.assertIn("unsupported_protocol", html)
        markdown = _markdown(self.ledger, chinese=False)
        self.assertIn("| 100.0% |", markdown)
        self.assertIn("C10", markdown)
        self.assertIn("`unsupported_protocol`", markdown)
        svg = ET.fromstring(_svg(self.ledger))
        svg_text = {element.text for element in svg.iter()}
        self.assertTrue({"C8", "C9", "C10", "C9 · Pass", "C10 · Skip"} <= svg_text)

    def test_inline_script_passes_node_syntax_check(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is needed to syntax-check the inline script")
        self.ledger["regressions_count"] = 0
        script = LeaderboardHTML(_html(self.ledger)).script
        self.assertTrue(script.strip())
        check = subprocess.run([node, "--check", "-"], input=script, encoding="utf-8", capture_output=True, timeout=10)
        self.assertEqual(check.returncode, 0, check.stderr)


if __name__ == "__main__":
    unittest.main()
