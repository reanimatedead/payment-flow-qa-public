"""Measures how much the k6 numbers wobble on a shared CI machine, and compares two commits fairly.

Why (sources):
- One k6 run per GitHub job is not comparable with another: each job lands on a different shared
  machine. On 2026-12-16 the same app measured p95 3.2 ms in one run and 69.9 ms in the next.
- Run both commits in the SAME job, alternating, in random order, and compare ratios, not absolute
  numbers ("relative benchmarking"): https://labs.quansight.org/blog/github-actions-benchmarks ,
  https://github.com/asayers/cbdr . Variability differs a lot between runs and machines, and repeated,
  interleaved trials on the same instance detect slowdowns most reliably (Laaber, Scheuner, Leitner,
  "Software Microbenchmarking in the Cloud. How Bad is it Really?", EMSE 24(4), 2019,
  https://doi.org/10.1007/s10664-019-09681-1).

What it does: for each round, in a random order, it starts one side's app on a fresh copy of the same
seeded database, runs perf/hr_load.js, and stops the app. Then per endpoint it reports the p95 of each
run, the median, the spread (coefficient of variation) and the ratio head/base of the medians.

Warm-up: the first PR run (2026-12-16) measured the job's very first k6 run at 89.6 ms p95 and every
later run of either side at about 3.6 ms, so the first round(s) are run and left out (--warmup, default 1).

When base and head are the same commit (the weekly run on main), the ratio shows pure noise.

Exit code 1 when an endpoint is slower beyond BOTH lines (ratio and absolute), so tiny numbers that
double from 3 ms to 6 ms do not fail the build:
  ratio of medians > --max-ratio (default 1.5) AND head median p95 > --min-ms (default 50).
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ENDPOINTS = ("manager_list", "manager_view", "update", "hr_search", "hr_list")


def _fmt(values: list[float]) -> str:
    return ", ".join(f"{x:.1f}" for x in values)


def summarize(runs: dict[str, list[dict]], max_ratio: float, min_ms: float) -> tuple[str, bool]:
    """runs: {"base": [k6 summary json, ...], "head": [...]}. Returns (markdown, regressed)."""
    lines = [
        (
            "| endpoint | base p95 per run (ms) | head p95 per run (ms) | base median | head median "
            "| head/base | spread base / head (CV) | verdict |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    regressed = False
    for ep in ENDPOINTS:
        vals = {side: [r["ms"][ep]["p(95)"] for r in runs[side] if r.get("ms", {}).get(ep)] for side in runs}
        if not vals.get("base") or not vals.get("head"):
            lines.append(f"| {ep} | - | - | - | - | - | - | no data |")
            continue
        med = {s: statistics.median(v) for s, v in vals.items()}
        cv = {s: (statistics.stdev(v) / statistics.mean(v) if len(v) > 1 and statistics.mean(v) else 0.0)
              for s, v in vals.items()}
        ratio = med["head"] / med["base"] if med["base"] else float("inf")
        slower = ratio > max_ratio and med["head"] > min_ms
        regressed |= slower
        if slower:
            verdict = "SLOWER"
        elif max(cv.values()) > 0.30:
            verdict = "ok (noisy: spread over 30%)"
        else:
            verdict = "ok"
        lines.append(
            f"| {ep} | {_fmt(vals['base'])} | {_fmt(vals['head'])} | {med['base']:.1f} | {med['head']:.1f} "
            f"| {ratio:.2f} | {cv['base']:.0%} / {cv['head']:.0%} | {verdict} |"
        )
    failed = {s: sum(1 for r in runs[s] if (r.get("http_req_failed") or {}).get("rate", 0) > 0.01) for s in runs}
    lines.append("")
    lines.append(f"Runs: base {len(runs['base'])}, head {len(runs['head'])}. "
                 f"Runs with more than 1% failed requests: base {failed['base']}, head {failed['head']}.")
    lines.append(f"Fails when head/base > {max_ratio} AND head median p95 > {min_ms:.0f} ms.")
    return "\n".join(lines), regressed or failed["head"] > 0


def _wait_healthy(url: str, seconds: float = 30) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.3)
    raise SystemExit(f"app did not become healthy at {url}")


def measure(side: str, code_dir: Path, template_db: Path, work: Path, round_no: int, a: argparse.Namespace) -> dict:
    db = work / f"{side}_{round_no}.sqlite"
    shutil.copy(template_db, db)
    env = {**os.environ, "HR_DB_PATH": str(db), "PYTHONPATH": str(code_dir)}
    app = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "hr_app.main:app", "--port", str(a.port), "--log-level", "warning"],
        cwd=code_dir, env=env,
    )
    try:
        _wait_healthy(f"http://localhost:{a.port}")
        out = work / f"{side}_{round_no}.json"
        k6_env = {**os.environ, "MANAGER_RPS": a.manager_rps, "UPDATE_RPS": a.update_rps,
                  "HR_SEARCH_RPS": a.hr_search_rps, "HR_LIST_RPS": a.hr_list_rps, "DURATION": a.duration}
        # The k6 script always comes from head, so both sides receive exactly the same traffic.
        subprocess.run(
            ["k6", "run", "--quiet", "-e", f"ACTORS={a.actors}", "-e", f"OUT={out}",
             "-e", f"BASE_URL=http://localhost:{a.port}", str(a.script)],
            env=k6_env, check=False,  # a threshold breach must not stop the other runs
        )
        return json.loads(out.read_text(encoding="utf-8"))
    finally:
        app.send_signal(signal.SIGINT)
        app.wait(timeout=30)
        db.unlink(missing_ok=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", type=Path, required=True, help="checkout of the base commit")
    p.add_argument("--head", type=Path, required=True, help="checkout of the commit under test")
    p.add_argument("--template-db", type=Path, required=True, help="database seeded once by perf/seed.py")
    p.add_argument("--actors", type=Path, required=True)
    p.add_argument("--script", type=Path, required=True, help="head's perf/hr_load.js")
    p.add_argument("--work", type=Path, default=Path("perf/out/variance"))
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--warmup", type=int, default=1,
                   help="rounds run first and left out of the comparison (cold machine, empty caches)")
    p.add_argument("--duration", default="20s")
    p.add_argument("--manager-rps", default="70")
    p.add_argument("--update-rps", default="10")
    p.add_argument("--hr-search-rps", default="10")
    p.add_argument("--hr-list-rps", default="1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--max-ratio", type=float, default=1.5)
    p.add_argument("--min-ms", type=float, default=50.0)
    p.add_argument("--report", type=Path, default=Path("perf/out/variance/report.md"))
    p.add_argument("--seed", type=int, default=None, help="random order seed (printed for reproducibility)")
    a = p.parse_args()
    # Each app runs with its own checkout as the working directory, so every path handed to it or to
    # k6 must be absolute (CI run of 2026-12-16: the base app could not open a relative HR_DB_PATH).
    for name in ("base", "head", "template_db", "actors", "script", "work", "report"):
        setattr(a, name, getattr(a, name).resolve())
    a.work.mkdir(parents=True, exist_ok=True)
    seed = a.seed if a.seed is not None else random.randrange(1_000_000)
    rng = random.Random(seed)
    runs: dict[str, list[dict]] = {"base": [], "head": []}
    order_log = []
    for r in range(a.warmup + a.rounds):
        sides = ["base", "head"]
        rng.shuffle(sides)
        for side in sides:
            result = measure(side, a.base if side == "base" else a.head, a.template_db, a.work, r, a)
            if r < a.warmup:
                order_log.append(f"({side} warm-up)")
                continue
            order_log.append(side)
            runs[side].append(result)
    table, regressed = summarize(runs, a.max_ratio, a.min_ms)
    report = "\n".join([
        "## k6 on a shared CI machine: base vs head, same job, interleaved",
        "",
        f"Order (seed {seed}): {' → '.join(order_log)}",
        "",
        table,
        "",
    ])
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(report, encoding="utf-8")
    (a.work / "runs.json").write_text(json.dumps(runs, indent=1), encoding="utf-8")
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(report)
    sys.exit(1 if regressed else 0)


if __name__ == "__main__":
    main()
