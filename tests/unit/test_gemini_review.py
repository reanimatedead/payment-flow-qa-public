"""The Gemini review is advisory: a slow or failing API must give a comment, never a red job."""
import importlib.util
import urllib.error
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "gemini_review", Path(__file__).resolve().parents[2] / "scripts" / "gemini_review.py"
)
gr = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gr)


@pytest.fixture
def run(monkeypatch, tmp_path):
    posted = []
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("BASE_SHA", "x")
    for name in ("GITHUB_REPOSITORY", "PR_NUMBER", "GITHUB_TOKEN"):
        monkeypatch.setenv(name, "x")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(gr, "_diff", lambda base: "diff --git a/x b/x\n+1\n")
    monkeypatch.setattr(gr, "_comment", lambda repo, pr, token, text: posted.append(text))

    def go(answers):
        calls = []

        def fake(key, model, text):
            calls.append(1)
            a = answers[len(calls) - 1]
            if isinstance(a, Exception):
                raise a
            return a

        monkeypatch.setattr(gr, "_gemini", fake)
        return gr.main(), posted, len(calls)

    return go


def test_timeout_then_answer_retries_once(run):
    code, posted, calls = run([TimeoutError("read timed out"), "review text"])
    assert (code, calls) == (0, 2)
    assert "review text" in posted[0]


def test_two_timeouts_still_green_with_a_note(run):
    code, posted, calls = run([TimeoutError(), urllib.error.URLError("down")])
    assert (code, calls) == (0, 2)
    assert "did not answer twice" in posted[0]


def test_quota_error_is_not_retried(run):
    err = urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)
    code, posted, calls = run([err])
    assert (code, calls) == (0, 1)
    assert "429" in posted[0]
