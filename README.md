# inferdiff-bench

Run the same `inferdiff` contract checks against local LLM engines and API relays, then publish one ranked set of results. The benchmark uses Python 3.11+ and `inferdiff>=0.1.1` and runs against both the 0.1.1 and v0.2 source trees.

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
| Median TTFT | Median of recorded request-level effective TTFTs, measured to the first substantive streamed frame. |
| P95 total | Nearest-rank 95th percentile of recorded request durations, pooled across selected probes and repeats. Missing timings are `null`. |
| Flake rate | Share of selected check IDs whose outcome changed across repeats. A single-repeat run reports `null`. |

Ranking sorts by P0 count ascending, grade descending, P1 count ascending, and median TTFT ascending. Missing TTFT sorts last on that criterion. Complete ties retain config order. Compare latency across runs made with the same profile and worker settings.

## Publish

- `results.json` contains the strict JSON ledger, checked outcomes, and request timing samples. Target endpoint metadata contains only hostnames.
- `leaderboard.en.md` and `leaderboard.zh.md` contain paste-ready tables, breach highlights, and shell-quoted `uvx inferdiff doctor` commands. The ledger records the tested `inferdiff` version. Use that version for reproduction, or use `python -m inferdiff doctor` with the matching checkout for a development version.
- `scorecard.svg` contains the C1–C8 matrix and median TTFT bars as a scalable, standalone image.
- `leaderboard.html` supports filtering, sorting, and expandable check details in an offline browser.

Reports publish check IDs, outcomes, and measurements. With the explicit `--allow-inline-keys` override, a target can use a literal `api_key`. Its reproduction command uses a local environment variable, usually `$INFERDIFF_BENCH_API_KEY`. The Markdown and HTML commands use POSIX shell quoting and include the configured endpoint route.

## Test

```sh
pip install "inferdiff>=0.1.1"
python -W error -m unittest discover -s tests -v
```
