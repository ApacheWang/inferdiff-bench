"""Render the public benchmark ledger and standalone leaderboard files."""

import json
import re
import unicodedata
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


CHECK_IDS = tuple(f"C{number}" for number in range(1, 9))
GRADES = ("A+", "A", "B", "C", "D", "E", "F", "SKIP")
STATUS_LABELS = {
    "pass": "Pass",
    "p0": "P0 breach",
    "p1": "P1 warning",
    "p2": "P2 advisory",
    "error": "Error",
    "skip": "Skip",
    "not_run": "Not run",
}
STATUS_COLORS = {
    "pass": "#57d9a6",
    "p0": "#ff7a8d",
    "p1": "#ffd081",
    "p2": "#8bb9ff",
    "error": "#d3a9ff",
    "skip": "#91a1b6",
    "not_run": "#64748b",
}
GRADE_COLORS = {
    "good": ("#14372e", "#7be7b8"),
    "warn": ("#3b2c16", "#ffd081"),
    "fail": ("#442333", "#ff9cab"),
    "skip": ("#26354b", "#c3d0e3"),
}
ISSUE_FIELDS = (
    ("p0", "p0_count"),
    ("p1", "p1_count"),
    ("p2", "p2_count"),
    ("error", "error_count"),
)
DETAIL_FIELDS = (*ISSUE_FIELDS, ("pass", "pass_count"), ("skip", "skip_count"), ("not_run", "not_run_count"))
_MD_HEADER_EN = (
    "| Rank | Engine / relay | Host | Model | Honesty grade | P0 | P1 | Pass | Pass Rate | Skip | "
    "Median TTFT (ms) | P95 total (ms) | Flake rate | Breached checks |"
)
_MD_HEADER_ZH = (
    "| 排名 | 引擎 / 中转 | 主机 | 模型 | 诚信等级 | P0 | P1 | 通过 | 通过率 | 跳过 | "
    "首 Token 中位数 (ms) | 总耗时 P95 (ms) | 波动率 | 违约检查 |"
)
_MD_SEPARATOR = "| ---: | --- | --- | --- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"


def write_reports(ledger: dict, output_dir: Path) -> None:
    """Write five UTF-8 public artifacts from one ranked, sanitized run."""
    public_ledger = {
        **ledger,
        "results": [
            {key: value for key, value in row.items() if key != "doctor_command"}
            for row in ledger["results"]
        ],
    }
    json_report = json.dumps(public_ledger, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    artifacts = {
        "leaderboard.en.md": _markdown(ledger, chinese=False),
        "leaderboard.zh.md": _markdown(ledger, chinese=True),
        "scorecard.svg": _svg(ledger),
        "leaderboard.html": _html(ledger),
        "results.json": json_report,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    lock = output_dir / ".inferdiff-bench.lock"
    lock.open("x").close()
    try:
        destinations = {filename: output_dir / filename for filename in artifacts}
        if any(path.exists() and not path.is_file() for path in destinations.values()):
            raise OSError("A report destination exists and is not a file.")
        with TemporaryDirectory(prefix=".inferdiff-bench-", dir=output_dir) as directory:
            staged = Path(directory)
            for filename, content in artifacts.items():
                (staged / filename).write_text(content, encoding="utf-8", newline="\n")
            for filename, destination in destinations.items():
                (staged / filename).replace(destination)
    finally:
        lock.unlink()


def _grade_tone(grade: str) -> str:
    if grade in {"A+", "A"}:
        return "good"
    if grade == "SKIP":
        return "skip"
    return "fail" if grade == "F" else "warn"


def _milliseconds(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}"


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def _check_ids(row: dict) -> tuple[str, ...]:
    if row.get("protocol", "openai") == "openai":
        return CHECK_IDS
    return tuple(row["checks"])


def _pass_rate(row: dict) -> float | None:
    selected = len(_check_ids(row)) - row["not_run_count"]
    return row["pass_count"] / selected if selected else None


def _md(value: object) -> str:
    single_line = " ".join(str(value).splitlines())
    safe = escape(single_line, quote=False).replace("|", "&#124;")
    return re.sub(r"([\\`*_\[\]~])", r"\\\1", safe)


def _fenced_command(command: str) -> list[str]:
    length = max((len(match) for match in re.findall(r"`+", command)), default=0)
    fence = "`" * max(3, length + 1)
    return [f"{fence}sh", command, fence]


def _demo_command(ledger: dict) -> str:
    return (
        f"python bench.py --demo --profile {ledger['profile']} --repeats {ledger['repeats']} "
        f"--max-workers {ledger['max_workers']} --timeout {ledger['timeout']}"
    )


def _issues(row: dict) -> list[tuple[str, str, dict]]:
    issues = []
    for check_id in _check_ids(row):
        check = row["checks"].get(check_id, {})
        status = check.get("status")
        if status in {"p0", "p1", "p2", "error"} or (
            status == "skip" and row.get("reason") == "unsupported_protocol"
        ):
            issues.append((check_id, status, check))
    return issues


def _version_note(version: str, *, chinese: bool, html: bool = False) -> str:
    def code(value: str) -> str:
        return f"<code>{escape(value)}</code>" if html else f"`{_md(value)}`"

    recorded = code(f"inferdiff {version}")
    source = code("uvx inferdiff")
    if ".dev" in version:
        pinned = code("python -m inferdiff")
        if chinese:
            return f"记录版本为 {recorded}。请使用同一份源码，将 {source} 换成 {pinned}。"
        return f"Recorded version {recorded}. Use the same source checkout and replace {source} with {pinned}."
    pinned = code(f"uvx --from inferdiff=={version} inferdiff")
    if chinese:
        return f"记录版本为 {recorded}。要固定版本，请将 {source} 换成 {pinned}。"
    return f"Recorded version {recorded}. To pin that release, replace {source} with {pinned}."


def _trend(delta: dict) -> tuple[str, str]:
    state = "REGRESSED" if delta.get("regressed") else delta["grade_delta"].split(":", 1)[0]
    ttft = delta.get("ttft_delta_ms")
    return state, "" if ttft is None else f" · {ttft:+d} ms"


def _markdown_header(*, chinese: bool, historical: bool) -> tuple[str, str]:
    header = _MD_HEADER_ZH if chinese else _MD_HEADER_EN
    if historical:
        heading = "变化" if chinese else "Trend"
        return f"{header} {heading} |", f"{_MD_SEPARATOR} --- |"
    return header, _MD_SEPARATOR


def _markdown_row(row: dict, *, historical: bool = False) -> str:
    grade = row["grade"]
    grade_icons = {"good": "🟢", "warn": "🟡", "fail": "🔴", "skip": "⚪"}
    badge = f"{grade_icons[_grade_tone(grade)]} **{_md(grade)}**"
    p0_count = row["p0_breach_count"]
    p0 = f"🔴 **P0 ×{p0_count}**" if p0_count else "0"
    breached = ", ".join(row["breached_check_ids"]) or "—"
    cells = [
        row["rank"], _md(row["name"]), _md(row["hostname"]), _md(row["model"]), badge,
        p0, row["p1_warn_count"], row["pass_count"], _percent(_pass_rate(row)), row["skip_count"],
        _milliseconds(row["median_ttft_ms"]), _milliseconds(row["p95_total_ms"]),
        _percent(row["flake_rate"]), _md(breached),
    ]
    if historical:
        cells.append(_md("".join(_trend(row["delta"]))) if row.get("delta") else "—")
    return "| " + " | ".join(map(str, cells)) + " |"


def _markdown(ledger: dict, *, chinese: bool) -> str:
    if chinese:
        title = "LLM 接口契约诚信榜"
        metadata = "UTC 测试日期 `{date}` · inferdiff `{version}` · `{profile}` 配置 · 重复 {repeats} 次"
        ranking = "依次按 P0 违约数升序、诚信等级降序、P1 警告数升序和首 Token 延迟中位数升序排名。"
        issue_title = "重点违约与异常"
        no_issues = "本次测试未检测到违约、警告或错误。"
        commands_title = "复现命令"
        command_help = "运行对应的 doctor 命令。带密钥占位符的命令需通过本地环境变量提供密钥。"
        no_command = "此目标的复现命令已隐藏。"
    else:
        title = "LLM Contract Honesty Leaderboard"
        metadata = "UTC run `{date}` · inferdiff `{version}` · `{profile}` profile · {repeats} repeat(s)"
        ranking = "Ranked by fewer P0 breaches, higher honesty grade, fewer P1 warnings, then lower median time to first token (TTFT)."
        issue_title = "Top breach and error highlights"
        no_issues = "This run recorded no breaches, warnings, or errors."
        commands_title = "Reproduce with inferdiff"
        command_help = "Run the matching doctor command. Supply credentials through the local environment when a key placeholder appears."
        no_command = "The reproduction command is unavailable for this target."

    historical = "regressions_count" in ledger
    lines = [
        f"# {title}", "",
        metadata.format(date=_md(ledger["date"]), version=_md(ledger["inferdiff_version"]),
                        profile=_md(ledger["profile"]), repeats=ledger["repeats"]),
        "", ranking, "",
        *_markdown_header(chinese=chinese, historical=historical),
    ]
    highlights = []
    for row in ledger["results"]:
        lines.append(_markdown_row(row, historical=historical))
        highlights.extend((row, *issue) for issue in _issues(row))

    lines.extend(["", f"## {issue_title}", ""])
    severity = {"p0": 0, "p1": 1, "p2": 2, "error": 3, "skip": 4}
    localized_status = (
        {"p0": "P0 违约", "p1": "P1 警告", "p2": "P2 提示", "error": "错误", "skip": "跳过"}
        if chinese else STATUS_LABELS
    )
    highlights.sort(key=lambda item: (severity[item[2]], item[0]["rank"], item[1]))
    for row, check_id, status, check in highlights[:8]:
        messages = check.get("details_zh") if chinese else None
        detail = " ".join(" ".join(messages or check.get("details", [])).split())
        suffix = f" · {_md(_shorten(detail, 180))}" if detail else ""
        reason = " · `unsupported_protocol`" if status == "skip" else ""
        lines.append(f"- **{_md(row['name'])}** · {check_id} · {localized_status[status]}{reason}{suffix}")
    if not highlights:
        lines.append(no_issues)

    if ledger.get("demo"):
        note = "此报告来自本地模拟服务。运行以下命令可重新生成。" if chinese else (
            "This report uses local mock providers. Run the command below to reproduce it."
        )
        lines.extend(["", f"## {commands_title}", "", note, "", *_fenced_command(_demo_command(ledger))])
        return "\n".join(lines) + "\n"

    lines.extend(["", f"## {commands_title}", "", command_help, "",
                  _version_note(ledger["inferdiff_version"], chinese=chinese)])
    for row in ledger["results"]:
        lines.extend(["", f"### {_md(row['name'])}", ""])
        command = row.get("doctor_command")
        lines.extend(_fenced_command(command) if command else [no_command])
    return "\n".join(lines) + "\n"


def _shorten(value: str, width: int) -> str:
    """Approximate the visual width of labels containing wide CJK characters."""
    size = 0
    for index, char in enumerate(value):
        if not unicodedata.combining(char):
            size += 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
        if size > width:
            return value[:index].rstrip() + "…"
    return value


def _xml(value: object) -> str:
    def valid(code: int) -> bool:
        return code in (9, 10, 13) or (
            0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF
        )

    return escape("".join(char if valid(ord(char)) else "�" for char in str(value)))


def _svg_marker(x: int, y: int, status: str, title: str) -> str:
    color = STATUS_COLORS[status]
    if status == "not_run":
        mark = f'<circle cx="{x}" cy="{y}" r="3" fill="{color}"/>'
    else:
        accent = "#101827"
        glyph_paths = {
            "pass": f"M{x - 4} {y}l3 3 5 -6",
            "p0": f"M{x - 3} {y - 3}l6 6m0 -6l-6 6",
            "p1": f"M{x - 3} {y}h6",
            "p2": f"M{x} {y}h.1",
            "error": f"M{x} {y - 4}v4m0 3h.1",
            "skip": f"M{x - 3} {y}h6",
        }
        fill = "none" if status == "skip" else color
        stroke = color if status == "skip" else accent
        mark = (
            f'<circle cx="{x}" cy="{y}" r="8" fill="{fill}" stroke="{color}"/>'
            f'<path d="{glyph_paths[status]}" fill="none" stroke="{stroke}" stroke-width="1.6" '
            'stroke-linecap="round" stroke-linejoin="round"/>'
        )
    return f"<g><title>{_xml(title)}</title>{mark}</g>"


def _svg(ledger: dict) -> str:
    rows = ledger["results"]
    width = 1360
    header_y = 180
    row_height = 62
    footer_y = header_y + 30 + row_height * len(rows) + 37
    height = footer_y + 41
    ttft_values = [row["median_ttft_ms"] for row in rows if row["median_ttft_ms"] is not None]
    scale = max(ttft_values, default=0)
    date = str(ledger["date"])[:10]
    metadata = f"inferdiff {ledger['inferdiff_version']} · {ledger['profile']} profile · {ledger['repeats']} repeat(s)"
    grade_x = 433
    active_checks = {check_id for row in rows for check_id in _check_ids(row)}
    ordered_checks = sorted(active_checks or CHECK_IDS, key=lambda item: int(item[1:]))
    check_x = {check: 549 + 45 * index for index, check in enumerate(ordered_checks)}
    bar_x = max(942, max(check_x.values()) + 56)
    bar_width = 1177 - bar_x
    header = [
        f'<text x="{x}" y="{header_y}" class="column"{anchor}>{label}</text>'
        for x, anchor, label in (
            (62, "", "RANK"), (124, "", "ENGINE / RELAY"),
            (grade_x, ' text-anchor="middle"', "GRADE"),
            *((x, ' text-anchor="middle"', check) for check, x in check_x.items()),
            (bar_x, "", "MEDIAN TTFT (MS)"),
        )
    ]
    chunks = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="title description">',
        '<title id="title">LLM Contract Honesty Leaderboard</title>',
        '<desc id="description">Ranked engines and relays with honesty grades, '
        'protocol check outcomes, and median time to first token.</desc>',
        """<defs>
  <clipPath id="target-label"><rect x="124" y="204" width="259" height="100%"/></clipPath>
  <style>
    text { font-family: system-ui, sans-serif; fill: #ecf2fb; }
    .title { font-size: 42px; font-weight: 740; letter-spacing: -1.4px; }
    .meta { font-size: 16px; fill: #a6b5ca; }
    .column { font-size: 12px; fill: #a6b5ca; font-weight: 700; letter-spacing: 1px; }
    .target { font-size: 17px; font-weight: 650; }
    .model { font-size: 12px; fill: #a6b5ca; }
    .rank { font-size: 16px; fill: #b2c6e1; font-weight: 650; }
    .grade { font-size: 15px; font-weight: 750; }
    .numeric { font-size: 14px; font-variant-numeric: tabular-nums; }
    .legend { font-size: 13px; fill: #b9c7da; }
  </style>
</defs>""",
        f'<rect width="{width}" height="{height}" rx="20" fill="#0d1422"/>',
        '<rect x="42" y="38" width="46" height="4" rx="2" fill="#8bb9ff"/>',
        '<text x="42" y="90" class="title">LLM Contract Honesty Leaderboard</text>',
        f'<text x="44" y="122" class="meta">{_xml(metadata)}</text>',
        f'<text x="1316" y="122" class="meta" text-anchor="end">{_xml(date)} UTC</text>',
        f'<rect x="42" y="151" width="1276" height="{footer_y - 171}" rx="12" fill="#131d2e" '
        'stroke="#26354b"/>',
        *header,
    ]
    for index, row in enumerate(rows):
        y = header_y + 44 + index * row_height
        fill = "#152036" if index % 2 == 0 else "#111b2c"
        name = str(row["name"])
        sublabel = f"{row['hostname']} · {row['model']}"
        grade_bg, grade_fg = GRADE_COLORS[_grade_tone(row["grade"])]
        ttft = row["median_ttft_ms"]
        chunks.extend([
            f'<g><title>{_xml(name)} ({_xml(sublabel)})</title>',
            f'<rect x="43" y="{y - 25}" width="1274" height="{row_height}" fill="{fill}"/>',
            f'<text x="62" y="{y + 12}" class="rank">#{row["rank"]}</text>',
            f'<g clip-path="url(#target-label)"><text x="124" y="{y + 3}" class="target">'
            f'{_xml(_shorten(name, 27))}</text><text x="124" y="{y + 22}" class="model">'
            f'{_xml(_shorten(sublabel, 40))}</text></g>',
            f'<rect x="{grade_x - 23}" y="{y - 7}" width="46" height="29" rx="14.5" fill="{grade_bg}"/>',
            f'<text x="{grade_x}" y="{y + 12}" class="grade" text-anchor="middle" '
            f'style="fill:{grade_fg}">{_xml(row["grade"])}</text>',
        ])
        for check, x in check_x.items():
            status = row["checks"].get(check, {}).get("status", "not_run")
            chunks.append(_svg_marker(x, y + 7, status, f"{check} · {STATUS_LABELS[status]}"))
        chunks.append(f'<rect x="{bar_x}" y="{y + 2}" width="{bar_width}" height="10" rx="5" fill="#26354b"/>')
        if ttft is not None and scale and ttft > 0:
            amount = bar_width * (ttft / scale)
            chunks.append(f'<rect x="{bar_x}" y="{y + 2}" width="{amount:.2f}" height="10" '
                          'rx="5" fill="#91b8ff"/>')
        chunks.append(f'<text x="1290" y="{y + 12}" class="numeric" text-anchor="end">'
                      f'{_milliseconds(ttft)}</text></g>')

    x = 51
    for status, label in STATUS_LABELS.items():
        chunks.extend([
            _svg_marker(x, footer_y, status, label),
            f'<text x="{x + 15}" y="{footer_y + 4}" class="legend">{label}</text>',
        ])
        x += 35 + 8 * len(label)
    if ttft_values:
        chunks.append(f'<text x="1316" y="{footer_y + 4}" class="legend" text-anchor="end">'
                      f'Bar scale 0–{_milliseconds(scale)} ms</text>')
    chunks.append("</svg>")
    return "\n".join(chunks) + "\n"


_HTML_STYLE = """
:root {
  color-scheme: dark;
  font: 15px/1.5 system-ui, sans-serif;
  color: #ebf1fb;
  background: #0d1422;
  --muted: #a9b8ce;
  --line: #2a3950;
  --panel: #141e30;
  --accent: #9abcff;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; }
main { max-width: 1440px; margin: 0 auto; padding: 56px 38px; }
h1 { margin: 0 0 8px; font-size: clamp(32px, 5vw, 58px); line-height: 1.1; letter-spacing: -.045em; }
h1::before { content: ""; display: block; width: 46px; height: 4px; background: var(--accent); margin-bottom: 22px; border-radius: 2px; }
h2 { margin: 0 0 12px; font-size: 18px; }
p { margin: 0; }
.metadata, .muted, .caption { color: var(--muted); }
.metadata { font-size: 16px; }
.toolbar { margin: 36px 0 12px; display: flex; align-items: end; flex-wrap: wrap; gap: 12px; }
.control { display: grid; gap: 5px; font-size: 13px; color: var(--muted); }
.toolbar .control:first-child { flex: 1 1 250px; }
input, select, button, textarea { font: inherit; color: inherit; }
input, select { height: 42px; padding: 0 12px; background: var(--panel); border: 1px solid var(--line); border-radius: 7px; }
input, select { max-width: 100%; }
button { cursor: pointer; background: none; border: 0; padding: 0; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.table-actions, .filter-chips, .copy-tools { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.table-actions { justify-content: space-between; margin-bottom: 12px; }
.filter-chips button, .copy-tools button { min-height: 42px; padding: 0 14px; border: 1px solid var(--line); border-radius: 7px; }
.filter-chips button { border-radius: 99px; }
.filter-chips button[aria-pressed="true"], .copy-tools button { background: var(--panel); color: var(--accent); border-color: var(--accent); }
#copy-status:not(:empty) { color: var(--muted); margin-bottom: 8px; }
#markdown-text { display: block; margin-bottom: 12px; width: 100%; background: var(--panel); padding: 10px; }
.table-scroll { overflow: auto; border: 1px solid var(--line); border-radius: 12px; }
table { width: 100%; min-width: 1050px; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { text-align: right; padding: 13px 11px; white-space: nowrap; }
thead th { background: var(--panel); color: #c3d0e3; font-size: 12px; vertical-align: top; }
th:first-child, td:first-child { padding-left: 18px; }
th:last-child, td:last-child { padding-right: 18px; }
th:nth-child(2), td:nth-child(2), th:last-child, td:last-child { text-align: left; }
tbody th, tbody td { border-top: 1px solid var(--line); }
.result:nth-of-type(4n+1) { background: #111b2b; }
.result:hover { background: #162238; }
.target { white-space: normal; overflow-wrap: anywhere; min-width: 190px; }
.target strong, .target small { display: block; }
.target small { color: var(--muted); }
.grade { display: inline-block; min-width: 34px; text-align: center; border-radius: 99px; padding: 3px 8px; font-weight: 800; }
.grade.good { background: #14372e; color: #7be7b8; }
.grade.warn { background: #3b2c16; color: #ffd081; }
.grade.fail { background: #442333; color: #ff9cab; }
.grade.skip, .trend.unchanged { background: #26354b; color: #c3d0e3; }
.trend { display: inline-block; border-radius: 99px; padding: 3px 9px; font-size: 11px; font-weight: 800; }
.trend.regressed { background: #442333; color: #ff9cab; }
.trend.improved { background: #14372e; color: #7be7b8; }
.trend.new { background: #203352; color: #b4ceff; }
.trend-latency { color: var(--muted); font-size: 12px; }
.hot { color: #ff9cab; font-weight: 750; }
.warning { color: #ffd081; font-weight: 750; }
th[aria-sort="ascending"] button::after { content: " ↑"; color: var(--accent); }
th[aria-sort="descending"] button::after { content: " ↓"; color: var(--accent); }
.expander { color: var(--accent); font-size: 13px; font-weight: 650; text-align: left; }
.expander::before { content: "+ "; }
.expander[aria-expanded="true"]::before { content: "− "; }
.detail-row > td { text-align: left; background: var(--panel); white-space: normal; padding: 20px 26px; }
.detail-row ul { margin: 6px 0 12px; padding-left: 20px; }
.detail-row li { margin: 6px 0; }
.run-commands { margin: 30px 0 0; }
.run-commands details { border-top: 1px solid var(--line); padding: 10px 0; }
.run-commands summary { cursor: pointer; }
pre { background: #0d1422; border: 1px solid var(--line); padding: 12px; border-radius: 7px; overflow: auto; }
.caption { margin-top: 11px; font-size: 13px; }
#empty { padding: 18px; color: var(--muted); }
@media (max-width: 600px) { main { padding: 32px 16px; } }
"""


_HTML_SCRIPT = r"""
const table = document.querySelector("#leaderboard");
const body = table.tBodies[0];
const results = Array.from(body.querySelectorAll(".result"), row => ({
  row,
  details: row.nextElementSibling,
  button: row.querySelector(".expander"),
  rank: Number(row.cells[0].dataset.value)
}));
const query = document.querySelector("#search");
const grade = document.querySelector("#grade");
const status = document.querySelector("#status");
const sortButtons = Array.from(table.querySelectorAll("[data-sort]"));
const filterButtons = Array.from(document.querySelectorAll("[data-filter]"));
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
let column = 0;
let direction = 1;
let filter = "all";

function update() {
  const needle = query.value.trim().toLocaleLowerCase();
  const isNumeric = sortButtons[column].dataset.sort === "number";
  const ordered = results.slice().sort((a, b) => {
    const left = a.row.cells[column].dataset.value;
    const right = b.row.cells[column].dataset.value;
    if (!left || !right) return Number(!left) - Number(!right) || a.rank - b.rank;
    const order = isNumeric ? Number(left) - Number(right) : collator.compare(left, right);
    return direction * order || a.rank - b.rank;
  });
  let shown = 0;
  for (const entry of ordered) {
    const row = entry.row;
    const matchesFilter = filter === "all" || (filter === "honest" && row.dataset.grade === "A+")
      || (filter === "breached" && row.dataset.breached === "true")
      || (filter === "regressions" && row.dataset.regressed === "true");
    const matchesStatus = !status.value || row.dataset.status.split(" ").includes(status.value);
    const visible = matchesFilter && (!grade.value || row.dataset.grade === grade.value) && matchesStatus
      && row.textContent.toLocaleLowerCase().includes(needle);
    row.hidden = !visible;
    entry.details.hidden = !visible || entry.button?.getAttribute("aria-expanded") !== "true";
    body.append(row, entry.details);
    shown += Number(visible);
  }
  document.querySelector("#count").textContent = `${shown} of ${results.length} targets`;
  document.querySelector("#empty").hidden = shown > 0;
}

for (const entry of results) {
  entry.button?.addEventListener("click", () => {
    const expanded = entry.button.getAttribute("aria-expanded") === "true";
    entry.button.setAttribute("aria-expanded", String(!expanded));
    entry.details.hidden = expanded;
  });
}
for (const [index, button] of sortButtons.entries()) {
  button.addEventListener("click", () => {
    sortButtons[column].parentElement.removeAttribute("aria-sort");
    direction = index === column ? -direction : 1;
    column = index;
    button.parentElement.setAttribute("aria-sort", direction === 1 ? "ascending" : "descending");
    update();
  });
}
for (const button of filterButtons) {
  button.addEventListener("click", () => {
    filter = button.dataset.filter;
    for (const chip of filterButtons) chip.setAttribute("aria-pressed", String(chip === button));
    update();
  });
}
query.addEventListener("input", update);
grade.addEventListener("change", update);
status.addEventListener("change", update);

const copyButton = document.querySelector("#copy-markdown");
const copyLanguage = document.querySelector("#markdown-language");
const copyStatus = document.querySelector("#copy-status");
const copyText = document.querySelector("#markdown-text");
copyButton.addEventListener("click", async () => {
  const heading = copyLanguage.selectedOptions[0].dataset.heading;
  const rows = Array.from(body.querySelectorAll(".result:not([hidden])"), row => row.dataset.markdown);
  const markdown = [heading, copyLanguage.dataset.separator, ...rows, ""].join("\n");
  try {
    await navigator.clipboard.writeText(markdown);
  } catch {
    copyText.value = markdown;
    copyText.hidden = false;
    copyText.focus();
    copyText.select();
    try {
      if (!document.execCommand("copy")) throw new Error("Clipboard write unavailable");
    } catch {
      copyStatus.textContent = "Markdown selected. Use your browser’s Copy command.";
      return;
    }
    copyButton.focus();
  }
  copyText.hidden = true;
  copyStatus.textContent = "Markdown table copied.";
});
"""


def _html_cell(text: object, value: object = None, *, classes: str = "") -> str:
    sortable = "" if value is None else escape(str(value))
    css_class = f' class="{classes}"' if classes else ""
    return f'<td data-value="{sortable}"{css_class}>{text}</td>'


def _html_trend(delta: dict) -> str:
    state, latency = _trend(delta)
    description = [delta["grade_delta"]]
    for key, label in (("new_breaches", "New checks"), ("resolved_breaches", "Resolved checks"),
                       ("new_p0_breaches", "New P0 breaches")):
        if delta.get(key):
            description.append(f"{label}: {', '.join(delta[key])}")
    title = escape(" · ".join(description))
    css_class = escape(state.lower())
    timing = f'<span class="trend-latency">{latency}</span>' if latency else ""
    return (f'<td title="{title}"><span class="trend {css_class}">{escape(state)}</span>'
            f'{timing}</td>')


def _html_row(row: dict, *, historical: bool = False) -> str:
    grade = row["grade"]
    rank = row["rank"]
    issues = _issues(row)
    statuses = {status for _, status, _ in issues}
    statuses.update(kind for _, _, check in issues for kind, key in ISSUE_FIELDS if check.get(key))
    status = " ".join(sorted(statuses)) or "clean"
    breached = ", ".join(row["breached_check_ids"])
    detail_id = f"details-{rank}"
    if issues:
        label = breached or "View checks"
        expand = (f'<button type="button" class="expander" aria-expanded="false" '
                  f'aria-controls="{detail_id}" aria-label="Check details for {escape(row["name"])}">'
                  f'{escape(label)}</button>')
    else:
        expand = "—"
    name, model, hostname = (escape(row[key]) for key in ("name", "model", "hostname"))
    sublabel = f"{model} · {hostname}"
    protocol = row.get("protocol", "openai")
    if protocol != "openai":
        sublabel += f" · {escape(protocol.title())}"
    p0_count = row["p0_breach_count"]
    p1_count = row["p1_warn_count"]
    pass_rate = _pass_rate(row)
    cells = [
        _html_cell(rank, rank),
        _html_cell(f"<strong>{name}</strong><small>{sublabel}</small>", row["name"], classes="target"),
        _html_cell(f'<span class="grade {_grade_tone(grade)}">{escape(grade)}</span>', GRADES.index(grade)),
        _html_cell(p0_count, p0_count, classes="hot" if p0_count else ""),
        _html_cell(p1_count, p1_count, classes="warning" if p1_count else ""),
        _html_cell(row["pass_count"], row["pass_count"]),
        _html_cell(_percent(pass_rate), pass_rate),
        _html_cell(row["skip_count"], row["skip_count"]),
        _html_cell(_milliseconds(row["median_ttft_ms"]), row["median_ttft_ms"]),
        _html_cell(_milliseconds(row["p95_total_ms"]), row["p95_total_ms"]),
        _html_cell(_percent(row["flake_rate"]), row["flake_rate"]),
    ]
    regression_attr = ""
    if historical:
        delta = row.get("delta", {})
        cells.append(_html_trend(delta) if delta else "<td>—</td>")
        regression_attr = f' data-regressed="{"true" if delta.get("regressed") else "false"}"'
    cells.append(f"<td>{expand}</td>")
    detail_items = []
    for check_id, kind, check in issues:
        counts = ", ".join(f'{STATUS_LABELS[issue]} ×{check[key]}' for issue, key in DETAIL_FIELDS
                           if check.get(key))
        details = check.get("details", [])
        evidence = f'<ul>{"".join(f"<li>{escape(detail)}</li>" for detail in details)}</ul>' if details else ""
        reason = " · <code>unsupported_protocol</code>" if kind == "skip" else ""
        detail_items.append(f"<li><strong>{check_id}</strong> · {counts or STATUS_LABELS[kind]}{reason}{evidence}</li>")
    contents = f'<ul>{"".join(detail_items)}</ul>' if detail_items else ""
    return (
        f'<tr class="result" data-grade="{escape(grade)}" data-status="{status}" '
        f'data-breached="{"true" if breached else "false"}"{regression_attr} '
        f'data-markdown="{escape(_markdown_row(row, historical=historical))}">{"".join(cells)}</tr>\n'
        f'<tr class="detail-row" id="{detail_id}" hidden><td colspan="{len(cells)}">{contents}</td></tr>'
    )


def _html(ledger: dict) -> str:
    rows = ledger["results"]
    historical = "regressions_count" in ledger
    has_unsupported = any(row.get("reason") == "unsupported_protocol" for row in rows)
    metadata = (
        f"{escape(ledger['date'])} UTC · inferdiff {escape(ledger['inferdiff_version'])} · "
        f"{escape(ledger['profile'])} profile · {ledger['repeats']} repeat(s)"
    )
    headings = (
        ("Rank", "number"), ("Engine / relay", "text"), ("Grade", "number"),
        ("P0", "number"), ("P1", "number"), ("Pass", "number"), ("Pass Rate", "number"), ("Skip", "number"),
        ("Effective TTFT (ms)", "number"), ("P95 total (ms)", "number"), ("Flake rate", "number"),
    )
    headers = []
    for index, (label, kind) in enumerate(headings):
        sort = ' aria-sort="ascending"' if index == 0 else ""
        headers.append(f'<th scope="col"{sort}><button type="button" data-sort="{kind}">{label}</button></th>')
    grade_choices = GRADES if has_unsupported else GRADES[:-1]
    grade_options = "".join(f"<option>{escape(grade)}</option>" for grade in grade_choices)
    skip_option = '<option value="skip">Skip</option>' if has_unsupported else ""
    trend_heading = '<th scope="col">Trend</th>' if historical else ""
    regression_chip = (
        '<button type="button" data-filter="regressions" aria-pressed="false">Regressions</button>'
        if historical else ""
    )
    md_header_en, md_separator = _markdown_header(chinese=False, historical=historical)
    md_header_zh, _ = _markdown_header(chinese=True, historical=historical)
    results = "\n".join(_html_row(row, historical=historical) for row in rows)
    commands = "\n".join(
        f"<details><summary>{escape(row['name'])}</summary>"
        f"<pre><code>{escape(row['doctor_command'])}</code></pre></details>"
        for row in rows if row.get("doctor_command")
    )
    command_section = ""
    if ledger.get("demo"):
        command_section = (
            '<section class="run-commands"><h2>Run the local demo again</h2>'
            f'<pre><code>{escape(_demo_command(ledger))}</code></pre></section>'
        )
    elif commands:
        version_note = _version_note(ledger["inferdiff_version"], chinese=False, html=True)
        command_section = (
            '<section class="run-commands"><h2>Reproduce with inferdiff</h2>'
            f'<p class="caption">{version_note}</p>{commands}</section>'
        )
    empty = " hidden" if rows else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LLM Contract Honesty Leaderboard</title>
<style>{_HTML_STYLE}</style>
</head>
<body>
<main>
  <header>
    <h1>LLM Contract Honesty Leaderboard</h1>
    <p class="metadata">{metadata}</p>
  </header>
  <div class="toolbar">
    <label class="control">Search targets<input id="search" type="search" placeholder="Engine, host, or model"></label>
    <label class="control">Honesty grade<select id="grade"><option value="">All grades</option>{grade_options}</select></label>
    <label class="control">Check status
      <select id="status">
        <option value="">All statuses</option><option value="clean">Clear</option>
        <option value="p0">P0 breach</option><option value="p1">P1 warning</option>
        <option value="p2">P2 advisory</option><option value="error">Error</option>{skip_option}
      </select>
    </label>
  </div>
  <div class="table-actions">
    <div class="filter-chips" role="group" aria-label="Quick filters">
      <button type="button" data-filter="all" aria-pressed="true">All</button>
      <button type="button" data-filter="honest" aria-pressed="false">Honest A+</button>
      <button type="button" data-filter="breached" aria-pressed="false" title="P0 breaches or P1 warnings">Breached</button>
      {regression_chip}
    </div>
    <div class="copy-tools">
      <label class="control">Markdown language
        <select id="markdown-language" data-separator="{escape(md_separator)}">
          <option value="en" data-heading="{escape(md_header_en)}">English</option>
          <option value="zh" data-heading="{escape(md_header_zh)}" lang="zh">中文</option>
        </select>
      </label>
      <button type="button" id="copy-markdown">Copy Markdown Table</button>
    </div>
  </div>
  <p id="copy-status" role="status"></p>
  <textarea id="markdown-text" aria-label="Markdown table" rows="5" readonly hidden></textarea>
  <div class="table-scroll" role="region" aria-label="Benchmark results" tabindex="0">
    <table id="leaderboard" aria-label="Ranked targets" aria-describedby="ranking">
      <thead><tr>{"".join(headers)}{trend_heading}<th scope="col">Check details</th></tr></thead>
      <tbody>{results}</tbody>
    </table>
    <p id="empty"{empty}>No matching targets.</p>
  </div>
  <p class="caption"><span id="count" role="status">{len(rows)} targets</span> ·
    <span id="ranking">Default rank uses P0 breaches, honesty grade, P1 warnings, and median effective TTFT.</span></p>
  {command_section}
</main>
<script>{_HTML_SCRIPT}</script>
</body>
</html>
"""
