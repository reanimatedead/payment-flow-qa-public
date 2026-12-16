"""Independent review of a pull request by Gemini (a different AI from the one that writes the code).

Why a different AI: language models rate their own output higher than others' of equal quality
(Panickssery, Bowman, Feng, "LLM Evaluators Recognize and Favor Their Own Generations", NeurIPS 2024,
https://arxiv.org/abs/2404.13076) and struggle to correct their own reasoning without outside feedback
(Huang et al., "Large Language Models Cannot Self-Correct Reasoning Yet", ICLR 2024,
https://arxiv.org/abs/2310.01798).

Advisory, never a gate: on 2026-12-16 Gemini's reviews of this repo were right 5 times out of 8 on one
change and 2 out of 3 on another. Each finding is reproduced (break the code, see a test fail) before
anyone acts on it. The comment says so.

Needs the repository secret GEMINI_API_KEY (Google AI Studio). Without it, the job writes a notice and
exits 0. Free-tier requests may be used by Google to improve its products
(https://ai.google.dev/gemini-api/docs/pricing): this repository holds fictitious data only.
Model: repository variable GEMINI_MODEL, default gemini-3.8-flash.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

MAX_DIFF_CHARS = 60_000
SKIP_PATHS = ("perf/results/", "docs/authz_mutation_check_result.txt", "*.lock")

PROMPT = """寄り添うな・客観的に出せ。あなたは独立したコードレビュー担当です。書き手は Claude（別の AI）で、
書き手には自分の成果物を高く評価する偏りがあるので、あなたの指摘が頼りです。
対象はマルチテナントの人事評価アプリと決済テストのリポジトリ（架空データ）です。
次を判定してください。
(a) 権限の抜け・他社データの漏れ (b) バグ（再現手順つき） (c) テストが見逃す壊し方を具体的に
(d) このまま merge してよいか（はい / 直してから / いいえ）と確率%。
各指摘に「ファイル名:行」「なぜ」「再現手順」「確信度%」を付けること。推測や好みの指摘は入れないこと。
指摘がなければ「指摘なし」と書くこと。

"""


def _diff(base: str) -> str:
    excludes = [f":(exclude){p}" for p in SKIP_PATHS]
    out = subprocess.run(["git", "diff", "--unified=3", f"{base}...HEAD", "--", ".", *excludes],
                         capture_output=True, text=True, check=True).stdout
    if len(out) > MAX_DIFF_CHARS:
        out = out[:MAX_DIFF_CHARS] + f"\n\n[diff truncated at {MAX_DIFF_CHARS} characters]"
    return out


def _gemini(key: str, model: str, text: str) -> str:
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps({"contents": [{"parts": [{"text": text}]}]}).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},  # key in a header, never the URL
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        body = json.load(r)
    parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts).strip() or "(empty answer)"


def _ask_with_one_retry(key: str, model: str, text: str) -> str:
    """The review is advisory: an API that is slow or down must not turn the PR red.
    One retry on a timeout or network error (PR #11, 2026-12-16: a 180 s read timeout failed the job)."""
    for attempt in (1, 2):
        try:
            return _gemini(key, model, text)
        except urllib.error.HTTPError as e:  # 429 quota, 404 model name, etc.: report, do not retry
            return f"(Gemini API error {e.code}: {e.reason}. No review this time.)"
        except (TimeoutError, urllib.error.URLError, OSError) as e:
            if attempt == 2:
                return f"(Gemini API did not answer twice: {type(e).__name__}. No review this time.)"
    return "(unreachable)"


def _comment(repo: str, pr: str, token: str, text: str) -> None:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues/{pr}/comments",
        data=json.dumps({"body": text}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    urllib.request.urlopen(req, timeout=30).close()


def main() -> int:
    key = os.environ.get("GEMINI_API_KEY", "")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not key:
        note = "Gemini review skipped: the repository secret GEMINI_API_KEY is not set."
        print(note)
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(note + "\n")
        return 0
    model = os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash"
    diff = _diff(os.environ["BASE_SHA"])
    if not diff.strip():
        print("no diff to review")
        return 0
    answer = _ask_with_one_retry(key, model, PROMPT + diff)
    text = (
        f"### Gemini review ({model}) — advisory\n\n"
        "書き手（Claude）とは別の AI による点検です。**指摘はそのまま信じず、コードを壊してテストが落ちるかで再現してから直します。**"
        "（2026-12-16 の実績：8件中5件、3件中2件が本物）\n\n---\n\n" + answer
    )
    _comment(os.environ["GITHUB_REPOSITORY"], os.environ["PR_NUMBER"], os.environ["GITHUB_TOKEN"], text)
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
