"""perf/variance.py decides pass/fail for the noise bot; these pin its rules."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("variance", Path(__file__).parents[2] / "perf" / "variance.py")
variance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(variance)


def run(p95s: dict, failed=0.0):
    return {"ms": {ep: {"p(95)": v} for ep, v in p95s.items()}, "http_req_failed": {"rate": failed}}


def runs(base, head, failed_head=0.0):
    return {"base": [run(b) for b in base], "head": [run(h, failed_head) for h in head]}


EPS = variance.ENDPOINTS


def same(v):
    return {ep: v for ep in EPS}


def test_identical_numbers_pass():
    _, bad = variance.summarize(runs([same(5)] * 3, [same(5)] * 3), 1.5, 50)
    assert not bad


def test_big_ratio_on_tiny_numbers_passes():
    # 3 ms -> 9 ms is a 3x ratio but far below what a person notices; the absolute line stops a false alarm.
    _, bad = variance.summarize(runs([same(3)] * 3, [same(9)] * 3), 1.5, 50)
    assert not bad


def test_real_slowdown_fails():
    _, bad = variance.summarize(runs([same(40)] * 3, [same(200)] * 3), 1.5, 50)
    assert bad


def test_one_slow_outlier_does_not_fail_because_medians_are_used():
    base = [same(40), same(40), same(40)]
    head = [same(40), same(400), same(42)]
    table, bad = variance.summarize(runs(base, head), 1.5, 50)
    assert not bad
    assert "noisy" in table


def test_failed_requests_on_head_fail_even_if_fast():
    _, bad = variance.summarize(runs([same(5)] * 3, [same(5)] * 3, failed_head=0.05), 1.5, 50)
    assert bad
