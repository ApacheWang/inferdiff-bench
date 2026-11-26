# inferdiff-bench

[![CI](https://github.com/ApacheWang/inferdiff-bench/actions/workflows/ci.yml/badge.svg)](https://github.com/ApacheWang/inferdiff-bench/actions/workflows/ci.yml)

Run the same `inferdiff` contract checks against local LLM engines and API relays, then publish one ranked set of results. The benchmark uses Python 3.11+ and `inferdiff>=0.1.1` and runs against both the 0.1.1 and v0.2 source trees.

## Try the demo

```sh
python -m pip install "inferdiff>=0.1.1"
python bench.py --demo --output-dir results
```

The demo starts four simulated providers on a temporary loopback HTTP endpoint and runs the real `inferdiff` checks against them. It needs no API key, GPU, or internet connection once `inferdiff` is installed. The default run uses all eight checks and writes all five reports listed below. The simulated responses reproduce the same check outcomes across runs, while measured latencies vary. `--profile`, `--repeats`, `--max-workers`, and `--timeout` also work with `--demo`.

The default run shows an honest engine (A+), a relay that omits stream usage (B), a relay that buffers streams and drops the opening role on tool calls (C), and a relay that claims success after truncating tool arguments (F).

## Run a benchmark

Install `inferdiff` with `python -m pip install 'inferdiff>=0.1.1'` or put a local checkout’s `src` directory on `PYTHONPATH`. Copy [targets.example.toml](targets.example.toml) to `targets.toml`, keep the targets you want to test, and adjust each URL and model ID. An explicit model ID keeps discovery from changing the comparison. A target with `api_key_env` reads that variable from the environment. A target without it runs anonymously. Base URLs accept ports and route prefixes and must omit user info, query strings, and fragments.

```sh
python bench.py --config targets.toml --profile full --repeats 3 --max-workers 4 --timeout 60 --output-dir results
```

For OpenAI targets, `quick` runs C1, C4, C5, C6, and C7. `full` runs C1–C8. `relay` omits C3. Repeats run sequentially on each target and the worker limit controls how many targets run in parallel. The timeout is the `inferdiff` socket timeout per probe request. A completed report has exit status `0` by default, including when it records breaches. Configuration and report generation errors have exit status `2`.

### Native Anthropic and Gemini targets

Set `protocol` to `"anthropic"` for Messages (C9) or `"gemini"` for Gemini SSE (C10). Each native target runs its own check on every repeat. The default `"openai"` runs the selected profile. With inferdiff 0.1.1, native targets appear as `SKIP` with reason `unsupported_protocol`.

A `.json` config uses a top-level `targets` list with the same fields as TOML.

```json
{
  "targets": [
    {
      "name": "Anthropic relay",
      "protocol": "anthropic",
      "base_url": "https://anthropic.example.invalid/v1",
      "model": "anthropic-model-id",
      "api_key_env": "BENCH_ANTHROPIC_KEY"
    },
    {
      "name": "Gemini relay",
      "protocol": "gemini",
      "base_url": "https://gemini.example.invalid/v1beta",
      "model": "gemini-model-id",
      "api_key_env": "BENCH_GEMINI_KEY"
    }
  ]
}
```

### Compare runs

Pass the previous run's `results.json` to `--previous`. For scheduled jobs, add `--fail-on-regression` to exit `2` after publishing reports if a previously A+ target drops in grade or records a new P0 breach. The comparison alone leaves the normal exit status in effect.

```sh
python bench.py --config targets.toml --profile full --repeats 3 \
  --previous last-week/results.json --fail-on-regression --output-dir results

python bench.py --demo --output-dir baseline
python bench.py --demo --previous baseline/results.json --output-dir results
```

The comparison uses sanitized provider identifiers. Keep target names, profiles, and worker settings consistent across runs. A matched target gets a grade trend, a signed effective TTFT change rounded to the nearest millisecond when both runs have timings, and its new and resolved P0/P1 check IDs. `regressions_count` and the HTML **Regressions** filter include every grade drop or new P0, even on targets that previously scored below A+. New targets appear as `NEW`. A matched target skipped because its protocol is unavailable has no comparable change.

## Scoring

| Measure | Definition |
| --- | --- |
| P0 and P1 counts | Distinct check IDs that reported a breach or P1 warning at least once. The ledger includes their IDs and the outcome of every repeat. |
| Honesty grade | **F** for any P0 breach or probe error, **C** for two or more P1 warnings, **B** for one P1 warning, **A** for a P2 advisory or an executed skip, and **A+** when every selected check passes. |
| Check matrix and counts | Each cell shows the worst observed outcome. A probe error ranks below a P0 breach and above warnings. Unselected checks are marked separately and do not lower the grade. |
| Pass rate | Share of selected checks whose worst recorded outcome is a pass. |
| Median TTFT | Median of recorded request-level effective TTFTs, measured to the first substantive streamed frame. |
| P95 total | Nearest-rank 95th percentile of recorded request durations, pooled across selected probes and repeats. Missing timings are `null`. |
| Flake rate | Share of selected check IDs whose outcome changed across repeats. A single-repeat run reports `null`. |

Ranking sorts by P0 count ascending, grade descending, P1 count ascending, and median TTFT ascending. Missing TTFT sorts last on that criterion. Complete ties retain config order. Compare latency across runs made with the same profile and worker settings.

## Publish

- `results.json` contains the strict JSON ledger, checked outcomes, and request timing samples. Target endpoint metadata contains only hostnames.
- `leaderboard.en.md` and `leaderboard.zh.md` contain paste-ready tables, breach highlights, and reproduction commands. Demo reports show how to rerun `bench.py --demo` with the same settings. Configured runs show shell-quoted `uvx inferdiff doctor` commands. Use the `inferdiff` version recorded in the ledger, or use `python -m inferdiff doctor` with the matching checkout for a development version.
- `scorecard.svg` contains the check matrix and median TTFT bars as a scalable, standalone image. It includes C9 and C10 when corresponding native targets are configured.
- `leaderboard.html` is self-contained. Sort by grade, pass rate, or median effective TTFT, and use the All, Honest A+, or Breached chips to narrow the view. A historical comparison adds a Regressions chip and a trend column, which also appears in the English and Chinese Markdown tables.

Reports publish check IDs, outcomes, measurements, and sanitized target metadata. Before running a reproduction command from Markdown or HTML, set `INFERDIFF_BENCH_BASE_URL` locally to the target's complete endpoint. These commands use POSIX shell quoting. With the explicit `--allow-inline-keys` override, a target can use a literal `api_key`. Its reproduction command references a local environment variable, usually `INFERDIFF_BENCH_API_KEY`.

## Test

```sh
pip install "inferdiff>=0.1.1"
python -W error -m unittest discover -s tests -v
```

Install Node.js to run the generated JavaScript checks. CI runs them on every matrix entry.
