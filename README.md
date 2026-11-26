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

Install `inferdiff` with `python -m pip install 'inferdiff>=0.1.1'` or put a local checkout’s `src` directory on `PYTHONPATH`. Copy [targets.example.toml](targets.example.toml) to `targets.toml`, keep the targets you want to test, and adjust each URL and model ID. An explicit model ID keeps discovery from changing the comparison. A target with `api_key_env` reads that variable from the environment. A target without it runs anonymously, even when `OPENAI_API_KEY` is set. Base URLs accept ports and route prefixes and must omit user info, query strings, and fragments.

```sh
python bench.py --config targets.toml --profile full --repeats 3 --max-workers 4 --timeout 60 --output-dir results
```

`quick` runs C1, C4, C5, C6, and C7. `full` runs C1–C8. `relay` omits C3. Repeats run sequentially on each target and the worker limit controls how many targets run in parallel. The timeout is the `inferdiff` socket timeout per probe request. A completed report has exit status `0`, including when it records breaches. Configuration and report generation errors have exit status `2`.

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
- `scorecard.svg` contains the C1–C8 matrix and median TTFT bars as a scalable, standalone image.
- `leaderboard.html` is self-contained. Sort by grade, pass rate, or median effective TTFT, and use the All, Honest A+, or Breached chips to narrow the view. Choose EN or 中文 and copy the current view as a Markdown table.

Reports publish check IDs, outcomes, and measurements. With the explicit `--allow-inline-keys` override, a target can use a literal `api_key`. Its reproduction command uses a local environment variable, usually `$INFERDIFF_BENCH_API_KEY`. The Markdown and HTML commands use POSIX shell quoting and include the configured endpoint route.

## Test

```sh
pip install "inferdiff>=0.1.1"
python -W error -m unittest discover -s tests -v
```

Install Node.js to run the generated JavaScript checks. CI runs them on every matrix entry.
