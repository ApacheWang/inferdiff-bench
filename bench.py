"""Run inferdiff canaries and publish a reproducible contract-honesty leaderboard."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPException
import math
import os
from pathlib import Path
import re
import shlex
from statistics import median
import sys
import tomllib
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING:
    from inferdiff import ProbeResult


CHECKS = {
    "C1": ("Tool-call token budget and argument integrity", "工具调用的 Token 预算与参数完整性"),
    "C2": ("Reasoning starvation guard", "推理耗尽输出预算检测"),
    "C3": ("Fixed completion budget", "固定生成预算"),
    "C4": ("Stream usage reporting", "流式用量统计"),
    "C5": ("Initial role and tool-call index", "首帧角色与工具调用索引"),
    "C6": ("UTF-8 multibyte integrity", "UTF-8 多字节完整性"),
    "C7": ("Stream buffering and token delivery", "流式缓冲与 Token 交付"),
    "C8": ("Seed consistency and relay drift", "随机种子一致性与中转漂移"),
}
DIAGNOSTICS = {
    "tool_json": ("The stream ended with incomplete tool arguments and an unexpected terminal status.",
                  "流结束时工具参数不完整，且终止状态与实际情况不符。"),
    "tool_stream": ("The tool-call stream signaled completion with incomplete or inconsistent arguments.",
                    "工具调用流标记为已完成，但参数不完整或存在不一致。"),
    "in_band": ("The server returned an error inside a successful HTTP response.",
                "服务器在成功的 HTTP 响应中返回了流内错误。"),
    "error": ("The probe could not complete because the target or its response was unavailable or invalid.",
              "目标或响应不可用，或响应无效，导致检查未能完成。"),
}
GRADE_ORDER = ("A+", "A", "B", "C", "F")
STATUS_ORDER = ("p0", "error", "p1", "p2", "skip", "pass", "not_run")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
TARGET_FIELDS = {"name", "base_url", "model", "api_key_env", "api_key"}


class ConfigError(ValueError):
    """A safe, purpose-written configuration diagnostic."""


@dataclass(frozen=True)
class Target:
    name: str
    base_url: str
    hostname: str
    model: str | None
    api_key_env: str | None
    api_key: str | None = field(repr=False)


def load_targets(path: Path, *, allow_inline_keys: bool = False) -> list[Target]:
    try:
        with path.open("rb") as config:
            data = tomllib.load(config)
    except (tomllib.TOMLDecodeError, UnicodeError):
        raise ConfigError("Invalid TOML configuration.") from None
    except OSError:
        raise ConfigError("Could not read the TOML configuration file.") from None

    rows = data.get("targets")
    if not isinstance(rows, list) or not rows or set(data) != {"targets"}:
        raise ConfigError("Configuration must contain one or more [[targets]] tables.")

    if not allow_inline_keys:
        for number, row in enumerate(rows, 1):
            if isinstance(row, dict) and "api_key" in row:
                raise ConfigError(
                    f"Target #{number} contains a plaintext inline API key. Use api_key_env, "
                    "or explicitly pass --allow-inline-keys."
                )

    targets = []
    names = set()
    for number, row in enumerate(rows, 1):
        label = f"Target #{number}"
        if not isinstance(row, dict):
            raise ConfigError(f"{label} must be a TOML table.")
        if set(row) - TARGET_FIELDS:
            raise ConfigError(f"{label} contains an unsupported field. Configure credentials via api_key_env.")
        if "api_key" in row and "api_key_env" in row:
            raise ConfigError(f"{label} must choose either api_key_env or an explicitly allowed inline API key.")

        def read_string(key: str, *, required: bool = False) -> str | None:
            if key not in row and not required:
                return None
            value = row.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"{label} needs a nonempty string for {key}.")
            return value.strip()

        name = read_string("name", required=True)
        if name in names:
            raise ConfigError(f"{label} has a duplicate name.")
        names.add(name)
        model = read_string("model")
        base_url = read_string("base_url", required=True)
        hostname = validate_base_url(base_url, label)

        key_env = read_string("api_key_env")
        key = read_string("api_key")
        if key_env is not None:
            if not ENV_NAME.fullmatch(key_env):
                raise ConfigError(f"{label} api_key_env must be an environment variable name.")
            key = (os.environ.get(key_env) or "").strip()
            if not key:
                raise ConfigError(f"{label} references an unset or empty API key environment variable.")
        if key is not None and (not key.isascii() or not key.isprintable()):
            raise ConfigError(f"{label} API key must contain printable ASCII characters.")

        targets.append(Target(name, base_url, hostname, model, key_env, key))
    return targets


def validate_base_url(url: str, label: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ConfigError(f"{label} has an invalid base_url.") from None
    if parts.username is not None or parts.password is not None:
        raise ConfigError(f"{label} base_url contains inline credentials. Use api_key_env.")
    if "?" in url or "#" in url:
        raise ConfigError(f"{label} base_url must omit query strings and fragments. Use api_key_env for credentials.")
    if (parts.scheme not in {"http", "https"} or not host or port == 0
            or "\\" in url or not url.isascii() or any(not 33 <= ord(char) <= 126 for char in url)):
        raise ConfigError(f"{label} needs an HTTP(S) base_url with a valid hostname and port.")
    return host


def public_text(value: str, secrets: tuple[str, ...]) -> str:
    """Remove credential-shaped text and known keys before the renderer sees it."""
    from inferdiff.redact import redact_secret_text

    value = "".join(char if char.isprintable() else " " for char in value)
    for form in (value, unquote(value)):
        if redact_secret_text(form) != form or any(key.casefold() in form.casefold() for key in secrets):
            return "[redacted]"
    return value


def doctor_command(target: Target, profile: str, timeout: float, secrets: tuple[str, ...]) -> str | None:
    url = public_text(target.base_url, secrets)
    args = ["uvx", "inferdiff", "doctor", url if url != "[redacted]" else "<BASE_URL>"]
    if target.model:
        model = public_text(target.model, secrets)
        model = model if model != "[redacted]" else "<MODEL_ID>"
        args.extend([f"--model={model}"] if model.startswith("-") else ["--model", model])
    args.extend(["--profile", profile, "--timeout", str(timeout)])
    if target.api_key is None:
        return "OPENAI_API_KEY='' " + shlex.join(args)
    candidates = (target.api_key_env, "INFERDIFF_BENCH_API_KEY", "BENCH_REPLAY_TOKEN")
    reference = next((name for name in candidates if name and public_text(name, secrets) != "[redacted]"), None)
    if reference is None:
        return None
    args.extend(["--api-key", "$" + reference])
    return shlex.join(args)


def milliseconds(value: object) -> float | None:
    if type(value) in (float, int) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def probe_status(probe: ProbeResult) -> str:
    if probe.status == "WARN":
        return "p1" if probe.severity == "P1" else "p2"
    return {"PASS": "pass", "FAIL": "p0", "SKIP": "skip"}.get(probe.status, "error")


def diagnostic_for(probe: ProbeResult | None, status: str) -> str | None:
    if status == "error":
        return "error"
    if status == "p0" and probe is not None:
        detectors = {item.detector_id for item in probe.findings}
        if "D4" in detectors or probe.summary == "HTTP 200 returned an in-band error event":
            return "in_band"
        if probe.probe_id == "C1" and probe.summary.startswith("incomplete tool JSON with unexpected terminal "):
            return "tool_json"
        if "D1" in detectors:
            return "tool_stream"
    return None


def run_once(target: Target, profile: str, timeout: float, number: int) -> tuple[dict, str | None]:
    from inferdiff import RecorderError, run_doctor
    from inferdiff.canary import PROFILE_PROBES

    headers = {"Authorization": f"Bearer {target.api_key}"} if target.api_key else None
    try:
        report = run_doctor(base_url=target.base_url, model=target.model, headers=headers,
                            profile=profile, timeout=timeout, save_dir=None)
    except (RecorderError, OSError, ValueError, HTTPException, RecursionError):
        # Exception text can contain the request URL or material echoed by the server.
        report = None

    selected = set(PROFILE_PROBES[profile])
    observed = {probe.probe_id: probe for probe in report.results} if report is not None else {}
    checks = {}
    for check_id in CHECKS:
        probe = observed.get(check_id)
        if probe is None:
            status = "error" if check_id in selected else "not_run"
            timings = []
        else:
            status = probe_status(probe)
            timings = [
                {"ttft_ms": milliseconds(trace.summary.timing.get("ttft_effective_ms")),
                 "total_ms": milliseconds(trace.summary.timing.get("total_ms"))}
                for trace in probe.traces
            ]
        check = {"status": status, "timings": timings}
        diagnostic = diagnostic_for(probe, status)
        if diagnostic is not None:
            check["diagnostic"] = diagnostic
        checks[check_id] = check
    return {"repeat": number, "checks": checks}, report.model if report is not None else None


def summarize_checks(runs: list[dict]) -> tuple[dict, dict, int]:
    checks = {}
    counts = dict.fromkeys(STATUS_ORDER, 0)
    flaky = 0
    for check_id, title in CHECKS.items():
        observations = [run["checks"][check_id] for run in runs]
        outcomes = [check["status"] for check in observations]
        reasons = {check.get("diagnostic") for check in observations}
        details = [title, *(text for key, text in DIAGNOSTICS.items() if key in reasons)]
        status = next(item for item in STATUS_ORDER if item in outcomes)
        counts[status] += 1
        flaky += len(set(outcomes) - {"not_run"}) > 1
        checks[check_id] = {
            "status": status,
            "details": [en for en, _ in details],
            "details_zh": [zh for _, zh in details],
            **{f"{item}_count": outcomes.count(item) for item in STATUS_ORDER},
        }
    return checks, counts, flaky


def honesty_grade(counts: dict) -> str:
    # Match inferdiff's wire grade, with the worst observed outcome for each check.
    if counts["p0"] or counts["error"]:
        return "F"
    if counts["p1"] >= 2:
        return "C"
    if counts["p1"] == 1:
        return "B"
    return "A" if counts["p2"] or counts["skip"] else "A+"


def run_target(target: Target, profile: str, repeats: int, timeout: float, secrets: tuple[str, ...]) -> dict:
    measurements = [run_once(target, profile, timeout, number) for number in range(1, repeats + 1)]
    runs = [run for run, _ in measurements]
    checks, counts, flaky = summarize_checks(runs)
    samples = [sample for run in runs for check in run["checks"].values() for sample in check["timings"]]
    ttft = [sample["ttft_ms"] for sample in samples if sample["ttft_ms"] is not None]
    totals = sorted(sample["total_ms"] for sample in samples if sample["total_ms"] is not None)
    observed_models = dict.fromkeys(model for _, model in measurements if model)
    model = target.model or ", ".join(observed_models) or "Auto-discovery unavailable"
    selected_count = len(CHECKS) - counts["not_run"]
    breach_ids = [check_id for check_id, check in checks.items() if check["p0_count"] or check["p1_count"]]
    return {
        "name": public_text(target.name, secrets),
        "hostname": public_text(target.hostname, secrets),
        "model": public_text(model, secrets),
        "grade": honesty_grade(counts),
        "p0_breach_count": counts["p0"],
        "p1_warn_count": sum(bool(check["p1_count"]) for check in checks.values()),
        "p2_count": counts["p2"],
        "error_count": counts["error"],
        "pass_count": counts["pass"],
        "skip_count": counts["skip"],
        "not_run_count": counts["not_run"],
        "median_ttft_ms": median(ttft) if ttft else None,
        "p95_total_ms": totals[math.ceil(0.95 * len(totals)) - 1] if totals else None,
        "flake_rate": flaky / selected_count if repeats > 1 else None,
        "breached_check_ids": breach_ids,
        "doctor_command": doctor_command(target, profile, timeout, secrets),
        "checks": checks,
        "runs": runs,
    }


@contextmanager
def without_ambient_api_key():
    """The benchmark CLI accepts only target-specific keys, including for local servers."""
    ambient = os.environ.pop("OPENAI_API_KEY", None)
    try:
        yield
    finally:
        if ambient is not None:
            os.environ["OPENAI_API_KEY"] = ambient


def rank_key(row: dict) -> tuple:
    ttft = row["median_ttft_ms"]
    return (row["p0_breach_count"], GRADE_ORDER.index(row["grade"]), row["p1_warn_count"],
            ttft if ttft is not None else math.inf)


def benchmark(targets: list[Target], profile: str, repeats: int, max_workers: int, timeout: float) -> dict:
    from inferdiff import __version__

    date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    keys = {target.api_key for target in targets if target.api_key}
    ambient = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if ambient:
        keys.add(ambient)
    secrets = tuple(sorted(keys))
    with without_ambient_api_key(), ThreadPoolExecutor(max_workers=min(max_workers, len(targets))) as pool:
        jobs = [pool.submit(run_target, target, profile, repeats, timeout, secrets) for target in targets]
        rows = sorted((job.result() for job in jobs), key=rank_key)
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return {"schema_version": 1, "date": date, "inferdiff_version": __version__, "profile": profile,
            "repeats": repeats, "max_workers": max_workers, "timeout": timeout, "results": rows}


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default diagnostics can interpolate arbitrary command line values.
        self.exit(2, "Invalid command-line arguments. Run bench.py --help for usage.\n")


def main(argv: list[str] | None = None) -> int:
    parser = SafeArgumentParser(prog="bench.py", description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--config", type=Path, help="TOML file with [[targets]] tables")
    source.add_argument("--demo", action="store_true", help="benchmark four local mock providers without credentials")
    parser.add_argument("--profile", choices=("quick", "full", "relay"), help="default: quick, or full in demo mode")
    parser.add_argument("--repeats", type=int, choices=range(1, 6), default=1, help="runs per target, default: 1")
    parser.add_argument("--max-workers", type=int, default=4, help="concurrent targets, default: 4")
    parser.add_argument("--timeout", type=float, help="per-probe socket timeout in seconds, default: 60, or 2 in demo mode")
    parser.add_argument("--output-dir", type=Path, default=Path("results"), help="report directory, default: results")
    parser.add_argument("--allow-inline-keys", action="store_true", help="allow literal api_key entries in TOML")
    args = parser.parse_args(argv)
    profile = args.profile or ("full" if args.demo else "quick")
    timeout = args.timeout if args.timeout is not None else (2.0 if args.demo else 60.0)

    try:
        if args.max_workers < 1:
            raise ConfigError("--max-workers must be a positive integer.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ConfigError("--timeout must be a positive finite number of seconds.")
        from render import write_reports

        if args.demo:
            from demo import demo_targets

            with demo_targets() as endpoints:
                targets = [Target(name, url, "127.0.0.1", model, None, None) for name, url, model in endpoints]
                ledger = benchmark(targets, profile, args.repeats, args.max_workers, timeout)
            ledger["demo"] = True
            for row in ledger["results"]:
                row.pop("doctor_command", None)
        else:
            targets = load_targets(args.config, allow_inline_keys=args.allow_inline_keys)
            ledger = benchmark(targets, profile, args.repeats, args.max_workers, timeout)
        write_reports(ledger, args.output_dir)
    except ConfigError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as error:
        message = "inferdiff>=0.1.1 must be importable." if error.name == "inferdiff" else "A benchmark module is missing."
        print(f"Error: {message}", file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print("Error: could not generate or write the benchmark reports.", file=sys.stderr)
        return 2
    except Exception:
        print("Error: benchmark execution failed.", file=sys.stderr)
        return 2

    print(f"Wrote five reports for {len(targets)} targets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
