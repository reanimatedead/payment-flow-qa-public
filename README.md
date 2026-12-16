# payment-flow-qa — 個人開発のポートフォリオ（業務経験ではない）

Test design and automation for a checkout / payment flow — the kind of flow where a bug means a customer is charged twice, charged the wrong amount, or refunded more than they paid.

決済フローを題材にした、テスト設計と自動テストのリポジトリです（日本語の説明は下にあります）。

> **What is real and what is simulated — stated plainly**
> - No real payment account, API key, card number, wallet or money is used anywhere.
> - Cards: Visa and Mastercard go through identical rules. Declines use Stripe's published test-token names; request shapes are checked against the official [stripe-mock](https://github.com/stripe/stripe-mock). The card networks themselves are not contacted.
> - Crypto: USDT, USDC, SOL and XRP are **simulated** — no blockchain is contacted. The tests encode each asset's real properties (USDC/USDT 6 decimals, SOL 9 decimals, XRP 6 decimals, XRP destination tags, token-vs-network pairs) and this repository's own policy for confirmations and quote expiry.

## What is tested, and why

Risk-first: the tests start from "what would hurt a customer or the business", not from the code.

| Risk | Example failure | Covered by |
|---|---|---|
| Double charge | User double-clicks, or the network retries the request | TC-08, TC-09, TC-27 (unit + browser) |
| Wrong amount | Gateway charges a different amount than the order | TC-12 |
| Over-refund | Partial refunds add up to more than was paid | TC-14, TC-15 |
| Bad input reaches the gateway | 0 yen, negative, decimal yen, huge amounts | TC-01 – TC-04, TC-21 (boundary values) |
| Decline handled badly | Order marked paid, or user stuck after a decline | TC-06, TC-07, TC-19, TC-26 |
| Integration drift | Our requests no longer match Stripe's API | TC-22 – TC-24 (contract) |
| One brand treated differently | Visa works, Mastercard double-charges or over-refunds | TC-28 – TC-31, TC-47 |
| Crypto precision | 7 decimals sent for a 6-decimal token; rounding leaves the merchant short | TC-32 – TC-34 |
| Crypto settlement | Paid before finality, underpaid by 1 unit, paid after the quote expired | TC-37 – TC-40, TC-43 |
| Crypto misrouting | Right token on the wrong network, wrong address, missing XRP destination tag | TC-41, TC-42, TC-46 |
| Crypto replay | One transaction used to pay two orders | TC-44, TC-45 |
| Concurrent requests | Two requests for one order reach the gateway at the same time | TC-50 (regression D-02) |
| Idempotency key reuse | A key from order A is replayed on order B | TC-48, TC-49 (regression D-01) |
| Forged / replayed webhook | Unsigned, tampered or old notification marks an order paid | TC-51 – TC-54 |
| Webhook delivery order | Retries and out-of-order events corrupt the order state | TC-55 – TC-60 |
| Crypto reorg / late indexing | A dropped block, or a watcher that notices an on-time payment late | TC-61, TC-62 |
| Real incidents (see below) | XRP partial payments, counterfeit USDT, USDC depeg, address poisoning, 7-block reorg, timeout after charge | TC-63 – TC-74 |

## Test layers

| Layer | Tool | What it proves | Speed |
|---|---|---|---|
| Unit (`tests/unit`) | pytest | Business rules: states, idempotency, refunds, boundaries | ms |
| API (`tests/api`) | FastAPI TestClient | HTTP status codes and machine-readable error codes | ms |
| Contract (`tests/contract`) | stripe-mock | Requests are valid against Stripe's OpenAPI spec | s |
| E2E (`tests/e2e`) | Playwright | A real browser: success, decline + retry, double click | s |

CI (GitHub Actions) runs every layer on each push, with stripe-mock as a service container.

**Size, counted honestly:** 74 distinct test functions; 125 test runs once parameters (brands, assets, boundary values) are expanded.

## Designed from real incidents

These failures happened to real exchanges, merchants and users. Each one became a rule in the code and a test that would fail without it.

| Incident | What went wrong | Rule in this repo | Tests |
|---|---|---|---|
| XRP "partial payments exploit" — a failed attempt on Bitfinex (Jan 2024) and earlier losses at other exchanges | With the partial-payment flag, `Amount` is only a maximum; integrations that credited `Amount` instead of `delivered_amount` were robbed ([XRPL docs](https://xrpl.org/docs/concepts/payment-types/partial-payments/), [CoinDesk](https://www.coindesk.com/tech/2024/01/15/in-failed-bitfinex-exploit-attempt-billions-in-xrp-moved/)) | Credit only `delivered_amount`; refuse XRP payments without it | TC-63 – TC-65 |
| Counterfeit "USDT" tokens | Anyone can deploy a token named USDT; only the issuer's contract/mint address identifies the real one ([imToken](https://support.token.im/hc/en-us/articles/59274708455193), [Luno](https://guide.luno.com/hc/en-gb/articles/13236491975837-Beware-of-fake-token-scams)) | Accept only issuer-published contracts ([Circle](https://developers.circle.com/stablecoins/usdc-contract-addresses)); EVM case-insensitive, Solana/Tron exact | TC-66 – TC-68 |
| USDC depeg after Silicon Valley Bank failed (Mar 2023) | USDC traded as low as ~$0.88 ([The Block](https://www.theblock.co/post/218993/usdc-and-dai-remain-at-about-0-90-following-circles-disclosure-of-funds-at-svb)) | No stablecoin quote without a USD/JPY reference; refuse when >2% off peg | TC-69, TC-70 |
| Address poisoning (e.g. ~50M USDT lost, Dec 2025) | Look-alike addresses planted in history get copied as the destination ([The Block](https://www.theblock.co/post/383423)) | Overpayment refunds go only to the exact address that paid | TC-71 |
| Ethereum beacon-chain 7-block reorg (May 2022) | Seven blocks were dropped from the canonical chain ([Ethereum RIG](https://rig.ethereum.org/post/visualising-the-7-block-reorg-on-the-ethereum-beacon-chain)) | Wait for finality (64 slots); `revert()` on reorg | TC-62, TC-72 |
| Timeout after the charge was created | The client cannot tell whether the charge happened; retrying with a new key double-charges ([Stripe docs](https://docs.stripe.com/error-low-level)) | After a timeout, only the same idempotency key may retry | TC-73, TC-74 |

### Checking that the tests can fail (mutation testing)

A test suite that never fails proves nothing. [mutmut](https://github.com/boxed/mutmut) was run over `service.py`, `crypto.py`, `webhooks.py` and `gateway.py` with the unit + regression + incident tests:

| Mutants | Killed | Not reached by these tests | Survived |
|---|---|---|---|
| 885 | 550 (incl. 2 timeouts) | 60 (Stripe adapter; exercised only by the contract tests) | 275 |

Survivors include changes to human-readable error text (tests assert error *codes*, not wording) and real gaps that are listed below rather than hidden.

### Defects found in self-review, and fixed

The first version passed all of its own tests and still had two payment bugs. They were found by reviewing the code as an outsider, reproduced, turned into failing tests, then fixed:

| ID | Defect | How it was found | Fix | Test |
|---|---|---|---|---|
| D-01 | An idempotency key used for order A, replayed on order B, marked **both** orders paid with **one** charge | Reproduced with two orders and one key | Key is bound to its order; the fake gateway, like Stripe, rejects a key reused with different parameters | TC-48, TC-49 |
| D-02 | Two concurrent requests for one order were **both** charged (the E2E double-click test passed only because the button disables itself) | Reproduced with threads and a slow gateway | Per-order lock around pay/refund (in production: a DB row lock or unique constraint) | TC-50 |
| D-03 | Crypto quote expiry was judged by when we *noticed* the payment, rejecting on-time payers when the watcher lagged | Review | Judge by the transaction's block time | TC-43, TC-61 |
| D-04 | No handling of chain reorganisations | Review | `revert()` undoes a payment whose block was dropped | TC-62 |
| D-05 | XRP destination tags were sequential (guessable) | Review | Random unique 32-bit tags | TC-36 |
| D-06 | Ethereum confirmation policy (12) did not match post-merge finality | Review | 64 slots (~2 epochs) | TC-37, TC-38 |

### Known gaps (not covered)

3-D Secure / SCA flows, authorization vs. capture, disputes and chargebacks, persistence (state is in memory), real blockchain RPC, exchange-rate sourcing, issuer freezes / sanctions screening, and chain halts (payments sent during an outage may be judged late). Some error codes (e.g. unknown quote, invalid rate) are not asserted.

HR app: the app is tested over a real TLS connection with a throwaway self-signed certificate (`tests/e2e_hr/test_tls.py`: every security header including HSTS, certificate actually verified, no plain-HTTP answer on the TLS port). Production TLS (a real certificate, a load balancer) is not part of this repository, and the ZAP scans still run against `http://localhost` (so ZAP 10106 "HTTP Only Site" stays ignored in `.zap/rules.tsv`). Container images in CI are pinned by digest as well as the Actions. Device tests emulate phones in desktop browsers (Playwright); they do not run on real phones.

## Test cases

| ID | Viewpoint | Input / action | Expected |
|---|---|---|---|
| TC-01 | Boundary (valid) | 1 / 3,000 / 1,000,000 yen | Order created |
| TC-02 | Boundary (invalid) | 0 / -1 / 1,000,001 yen | `invalid_amount` |
| TC-03 | Type | 100.5, "3000", true | Rejected |
| TC-04 | Currency | USD | `unsupported_currency` |
| TC-05 | Normal | Valid card | Paid, charged exactly once for the exact amount |
| TC-06 | Decline | Declined / insufficient funds / expired | Stays pending, nothing charged |
| TC-07 | Recovery | Decline, then another card | Paid, one charge, decline history kept |
| TC-08 | Idempotency | Same key sent twice | One charge |
| TC-09 | Idempotency | Paid order, new key | `already_paid`, still one charge |
| TC-10 | Validation | No idempotency key | Rejected |
| TC-11 | Not found | Unknown order | `not_found` |
| TC-12 | Integrity | Gateway returns a different amount | Not marked paid |
| TC-13 | Refund | Full refund | `refunded` |
| TC-14 | Refund | 1,000 + 2,000 of 3,000 | `partially_refunded` → `refunded` |
| TC-15 | Refund | 2,500 then 501 of 3,000 | `over_refund`, total stays 2,500 |
| TC-16 | Refund | Unpaid order | `not_paid` |
| TC-17 | Refund | 0 / negative | `invalid_amount` |
| TC-18 – 21 | API | Pay / decline / 404 / bad amount | 200 / 400 + code / 404 / 400 |
| TC-22 – 24 | Contract | PaymentIntent, Refund, malformed request | Accepted / accepted / rejected by schema |
| TC-25 – 27 | E2E | Purchase, decline + retry, double click | Completion shown / retry works / one charge |
| TC-28 – 30 | Card brands | Visa and Mastercard: pay, double submit, partial + over-refund | Same result for both brands |
| TC-31 | Card brands | Unknown payment method | Refused, nothing charged |
| TC-32 – 33 | Crypto units | USDC/USDT/SOL/XRP amounts ↔ base units | Exact conversion; extra decimals rejected |
| TC-34 | Crypto quote | 1,000 JPY at 149.99 JPY/USDC | Rounded **up** (6.667112), never short |
| TC-35 – 36 | Crypto quote | Unsupported pair (USDC on Tron); XRP quotes | Rejected; each XRP quote gets its own tag |
| TC-37 – 40 | Crypto settle (all 7 token/network pairs) | Exact / too few confirmations / 1 unit short / overpaid | Paid / pending / `underpaid` / paid + difference recorded |
| TC-41 – 46 | Crypto settle | Wrong network, wrong or missing XRP tag, expired quote, reused tx, repeated report, wrong address | Rejected / rejected / `quote_expired` / `duplicate_tx` / idempotent / rejected |
| TC-47 | E2E | Mastercard purchase in the browser | Completion shown, brand recorded |
| TC-48 – 49 | Regression D-01 | Key reused on another order; same key, different amount | `idempotency_key_reused`; gateway refuses |
| TC-50 | Regression D-02 | 5 concurrent requests (same key / different keys) | Exactly one charge |
| TC-51 – 52 | Webhook signature | Our signer ↔ official `stripe` SDK, both directions | Accepted both ways |
| TC-53 – 54 | Webhook signature | Tampered payload, wrong secret, garbage header, 301 s old | Rejected |
| TC-55 – 57 | Webhook processing | Duplicate delivery, late `payment_failed`, refunds out of order | Once only, stays paid, larger total kept |
| TC-58 – 60 | Webhook processing | Wrong amount, unknown payment, refund > paid | Rejected |
| TC-61 – 62 | Crypto | On-time tx noticed an hour late; reorg drops the tx | Accepted; order reverts and can be paid again |
| TC-63 – 74 | Incidents | See "Designed from real incidents" | Each failure mode refused or handled |

## HR app（人事評価アプリ）：権限・負荷・セキュリティ

決済とは別に、架空の人事評価アプリ（`hr_app/`、FastAPI + SQLite）で「他人・他社の評価が見えない／変えられない」ことと、評価入力期間の負荷を確認しています。会社・人物・評価はすべて架空です。実装は Claude Code、設計とテスト観点は本人です。

| 何を | どこ | 件数・数字 |
|---|---|---|
| 権限のデシジョンテーブル（120 通り → 35 ケース）・IDOR・認可ルールを壊すと赤になる確認 | [`docs/authz_decision_table.md`](docs/authz_decision_table.md)、`tests/authz` | 66 件 |
| 単体（検索 SQL・認可ルール・セキュリティヘッダー） | `tests/hr_unit` | 46 件 |
| ブラウザ（Playwright） | `tests/e2e_hr` | 3 件 |
| 負荷（k6、画面と同じ動き：上長が一覧→評価→保存、人事の検索と一覧。上長 70・更新 10・人事検索 10・人事一覧 1 件/秒、p95 < 500ms・失敗率 < 1%・一覧 < 200KB。数字は同時に使う人数と締め切り前の集中を**仮定**して計算した値で、実データではない） | [`perf/README.md`](perf/README.md)、[`docs/perf_search_slowdown.md`](docs/perf_search_slowdown.md) | 上長の一覧 p95：修正前 60 秒で時間切れ（失敗 31%）→ 修正後 3.2ms。人事の一覧：9.8MB → 9.8KB（CI、5万人）。検索 p95：4,810.6ms → 6.3ms |
| ZAP（baseline と API スキャン） | 下の表 | 最新の実測：FAIL 0。baseline 7 URL・WARN 4 種、API スキャン 50 URL・WARN 2 種（どちらも要対応は残っていない） |

CI は 2 本に分けています（決済側の `ci.yml` はそのまま）。
- `.github/workflows/hr_qa_ci.yml`：`hr_app/**`・`tests/authz/**`・`tests/e2e_hr/**`・`tests/hr_unit/**` が変わった push / PR で、単体 → 権限（並列）→ 変異チェック → Playwright。
- `.github/workflows/hr_qa_security_perf.yml`：手動と週 1 回。アプリを起動して ZAP baseline（`/ui` から）・k6・ZAP API スキャン（OpenAPI、ログイン済み）を流し、結果を artifact に保存。時間がかかり、外部の Docker イメージに頼るので、push ごとには回しません。

### ZAP の結果（実測）

`hr-qa-security-perf` を手動で実行した結果です。3 回分を並べています。どの回も FAIL は 0 件です。

| run | 対象のコード | baseline の起点 | baseline：URL / WARN / PASS | API スキャン：URL / WARN / PASS |
|---|---|---|---|---|
| 49119534113 | main `a15115b`（対策前） | `/` | 3 / 1 種（10049 ×3） / 67 | （未導入） |
| 49123520563 | main `b5f98c9`（`/api` に no-store） | `/ui` | 5 / 8 種 / 60 | 45 / 6 種 / 115 |
| 49127009162 | `fix/security-headers` `1318460`（全応答にセキュリティヘッダー） | `/ui` | 7 / 4 種 / 64 | 50 / 2 種 / 119 |

- 1 回目は網羅が浅い回でした。起点の `/` が 404 でどこにもリンクしていないため、巡回できたのは 3 URL だけです。2 回目からは起点を `/ui` にし、API は OpenAPI（`/openapi.json`）を読ませてログイン済みでスキャンしています。2 回目の API スキャンは OpenAPI から 12 URL、3 回目は 14 URL を取り込みました（`/ui/app.js`・`/ui/app.css` が増えた分）。
- API スキャンがログインできていたことは、サーバーのアクセスログで確かめました。`/api` への応答は 200・404・422 だけで、401 はありません。
- 2 回目で `/ui` を巡回できるようになり、予想していた警告（CSP なし・クリックジャッキング対策なし・nosniff なし・Permissions-Policy なし・COEP/CORP なし）が実際に出ました。3 回目ではそれらが消えています。

**対応した警告**

| アラート（ZAP ID） | 出ていた場所（2 回目） | 対応 | 3 回目 |
|---|---|---|---|
| Storable and Cacheable Content（10049） | `/`・`/robots.txt`・`/sitemap.xml`（404）、`/ui`（1 回目は `/api` 以外の 3 URL） | 全応答に `Cache-Control: no-store` と `Pragma: no-cache` | 「Non-Storable Content」に変わった＝保存されない設定が届いている（下の表） |
| Content Security Policy (CSP) Header Not Set（10038） | `/ui` | `default-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`。インラインの script/style は `/ui/app.js`・`/ui/app.css` に移し、`'unsafe-inline'` は使っていない | 消えた |
| Missing Anti-clickjacking Header（10020） | `/ui` | `X-Frame-Options: DENY`（CSP の `frame-ancestors 'none'` と二重） | 消えた |
| X-Content-Type-Options Header Missing（10021） | `/ui`・`/health`・`/openapi.json` | `nosniff` | 消えた |
| Permissions Policy Header Not Set（10063） | `/ui` | `camera=(), microphone=(), geolocation=(), payment=(), usb=()` | 消えた |
| Insufficient Site Isolation Against Spectre（90004）：COEP・CORP | `/ui`・`/health`・`/openapi.json` | `Cross-Origin-Embedder-Policy: require-corp`、`Cross-Origin-Resource-Policy: same-origin`。画面が読み込むのは同じオリジンのファイルだけなので、`/ui` は壊れなかった（実ブラウザで確認） | 消えた |

ヘッダーは 1 つのミドルウェアで全応答（`/api`・`/ui` とそのファイル・`/health`・404 を含むエラー）に付けています。`tests/hr_unit/test_security_headers.py` で、パスの種類ごとにヘッダーがそろっていることと、`/ui` にインラインの script・style・イベント属性が残っていないことを確かめています。

**残っている警告（3 回目）と判定**

| アラート（ZAP ID） | リスク | 場所 | 判定 | 理由 |
|---|---|---|---|---|
| Non-Storable Content（10049） | 情報 | baseline：`/`・`/robots.txt`・`/sitemap.xml`・`/ui`・`/ui/app.css`。API スキャン：`/api/*`・`/health`・`/openapi.json` | 許容（意図どおり） | 証拠は `no-store`。「保存されない」という報告で、狙った状態そのもの |
| Information Disclosure - Suspicious Comments（10027） | 情報 | `/ui/app.js` | 誤検知 | コメント「names and comments are user data」の `user` という単語に反応しただけ。秘密は書いていない |
| Modern Web Application（10109） | 情報 | `/ui` | 許容 | JS で描画するページだという通知で、弱点ではない |
| Unexpected Content-Type was returned（100001） | 低 | `/ui`・`/ui/app.js`・`/ui/app.css`（と末尾 `/` 付き。307 で元に戻る） | 許容 | API スキャンは JSON を期待するが、画面の HTML・JS・CSS は意図どおりの型。API（`/api/*`）では出ていない |
| Insufficient Site Isolation Against Spectre（90004）：COOP | 低 | `/ui` | 未対応（低） | `Cross-Origin-Opener-Policy` が無い。付けるなら `same-origin` で、画面はポップアップを使わないので影響は無い見込み。次の小さな修正候補 |

**限界**
- ZAP の結果は「この設定・この URL では出なかった」という意味です。
- 認可の抜け（IDOR）や業務ロジックは、ZAP では判断できません（下の「baseline スキャンでは見つからないもの」）。
- API スキャンには攻撃の通信も含まれます。CI の使い捨てのサーバーにだけ向けています。

**CI の設定で直したこと**
- 3 回目の前に 1 度、API スキャンが「Address already in use」で起動できずに失敗しました（run 49125565889）。
- 原因：`--network=host` で動く ZAP では、スクリプトがランダムに選んだポートを、ZAP 自身の OAST コールバックが先に使ってしまうことがあります。
- 対策：両方のスキャンで ZAP のポートを `-P 8090` に固定しました。8090 は OS がランダムに割り当てる範囲（32768〜60999）の外です。

手順（再実行するとき）
1. GitHub の Actions → `hr-qa-security-perf` → Run workflow。
2. 終わったら artifact `zap_baseline_report`・`zap_api_scan_report`（HTML / JSON / Markdown）と `hr-k6-result` をダウンロード。
3. JSON の `site[].alerts[]` から `pluginid`・`name`・`riskdesc`・`instances` の URL を表に写す。
4. 1 件ずつ「本当に悪用できるか」「このアプリに当てはまるか」で判定し、理由を書く。要対応はアプリを直して再実行する。許容・誤検知は理由を残し、`rules_file_name`（`.zap/rules.tsv`）で IGNORE にする。

### baseline スキャンでは見つからないもの

ZAP baseline は、ページを巡回して**応答を見るだけ**（攻撃の通信を送らない）です。次のものはこの検査の外にあり、別の手段で確かめています。

- **SQL インジェクション・XSS などの注入**：攻撃文字列を送らないので見つからない。名前検索は SQL を組み立てず `?` で値を渡し、`%`・`_` を文字として扱うことを `tests/hr_unit` で確認。画面は `textContent` だけで描画。見つけに行くなら ZAP の active scan（`zap-full-scan`）や `zap-api-scan`（`/openapi.json` を読む）。
- **認可の抜け（IDOR、他社のデータが見える等）**：ZAP はログインしないし、「誰に何が見えてよいか」を知らない。ここは `tests/authz` の 35 ケース＋IDOR 12 件と、ルールを壊すと赤になる確認が担当。
- **ログイン後の画面と API**：baseline はトークンを持たないので、API はログイン前の 401 応答しか見ない。1 回目は起点の `/` が 404 だったため、巡回できたのは 3 URL だけだった。今は起点を `/ui` にし、API はログイン済みの API スキャンで補っている（上の表）。
- **業務ロジック**：締切後でも評価を直せてしまう、2 人が同時に保存すると後の保存が前の内容を黙って上書きする、など。ZAP は仕様を知らないので判断できない（このアプリは締切も同時保存の検出もまだ持っていない）。
- **負荷・DoS**：k6 側で扱う。

## 自動で回っている点検（ボット一覧）

どの点検も GitHub Actions で自動で動きます。リンクから、設定と過去の実行結果をたどれます。

| ボット | いつ動く | 何を止めるか | 設定 / 実行結果 |
|---|---|---|---|
| 決済アプリのテスト | push・PR | 単体・API・回帰・実際の事件の再現・Stripe 契約・画面のテスト（125 件） | [ci.yml](.github/workflows/ci.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/ci.yml) |
| 人事アプリのテスト | 人事アプリの変更 | 単体・権限の表・すり抜け攻撃・ルールを壊すと赤になる確認・画面 | [hr_qa_ci.yml](.github/workflows/hr_qa_ci.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/hr_qa_ci.yml) |
| 画面サイズのボット | 画面の変更・毎週水曜 | デスクトップ 3 種（Chromium・Firefox・WebKit）と iPhone SE・iPhone 15・Pixel 7・Galaxy S24・iPad Mini。横にはみ出す・ボタンが 44px 未満・ラベルが折れる・タップで動かない | [ui_devices.yml](.github/workflows/ui_devices.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/ui_devices.yml) |
| 負荷とセキュリティ | 毎週月曜・手動 | k6 の合格ライン、ZAP の警告（理由のない警告は全部止める。理由は [.zap/rules.tsv](.zap/rules.tsv)） | [hr_qa_security_perf.yml](.github/workflows/hr_qa_security_perf.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/hr_qa_security_perf.yml) |
| 計測ぶれのボット | 人事アプリ・負荷の PR・毎週木曜 | 同じマシンで main と PR を交互に 5 回ずつ測り、比で比べる。1.5 倍超かつ 50ms 超で止める。毎週は main 同士でマシンのぶれそのものを測る（方法と出典は [perf/variance.py](perf/variance.py)） | [perf_variance.yml](.github/workflows/perf_variance.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/perf_variance.yml) |
| 履歴の秘密検査 | push・PR・毎週火曜 | 過去の全 commit から鍵・パスワードを探す（gitleaks） | [secret_scan.yml](.github/workflows/secret_scan.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/secret_scan.yml) |
| PR の関門 | PR | lint の指摘を増やす PR を止める。Gemini（書き手とは別の AI）のレビューをコメントで付ける（止めない。指摘は再現してから直す） | [pr_gate.yml](.github/workflows/pr_gate.yml) / [実行](https://github.com/reanimatedead/payment-flow-qa/actions/workflows/pr_gate.yml) |

| 依存関係の更新 | 毎週（公開から 7 日待つ） | Actions は書き換えのできないコミットの指紋（SHA）で固定し、更新は Dependabot が PR で提案する。その PR も上の点検を全部通る | [dependabot.yml](.github/dependabot.yml) |

まだ人の手でやっていること：Gemini の指摘の再現と採否、負荷試験の目標値の前提（[perf/README.md](perf/README.md)）の見直し。

## Run locally

```bash
pip install -e ".[test]"
python -m playwright install chromium
stripe-mock &            # go install github.com/stripe/stripe-mock@latest (optional; contract tests skip without it)
pytest -q
```

---

## 日本語の説明

決済で起きると困ること（二重に請求される・金額がずれる・払った額より多く返金される）から逆算して、テストを設計しています。

- **単体テスト**：注文の状態、二重決済の防止（同じリクエストの再送で二度請求しない）、返金の上限、金額の境界値（0円・マイナス・小数・上限超え）
- **APIテスト**：HTTPの状態コードと、機械で読めるエラーコード
- **契約テスト**：Stripe公式の stripe-mock で、送るリクエストがStripeのAPI仕様に合っているかを確認
- **E2Eテスト**：Playwrightで実際のブラウザを動かし、購入完了・拒否からの再試行・ダブルクリックでも1回しか請求されないことを確認
- **カードの種類**：VisaとMastercardを同じ条件（支払い・二重送信・一部返金・返金の上限）で確認
- **暗号資産（再現テスト）**：USDT・USDC・SOL・XRPについて、小数点の桁数（USDC/USDTは6桁、SOLは9桁、XRPは6桁）、確認回数が足りないうちは支払い扱いにしない、1単位でも足りなければ拒否、見積もりの期限切れ、同じ取引で2つの注文を払えない、同じトークンでもネットワーク違いは拒否、XRPの宛先タグ違いは拒否、を確認。本物のブロックチェーンにはつないでいません
- **Webhook（決済結果の後からの通知）**：署名の確認（Stripe公式ライブラリと相互に検証）、改ざん・古い通知の拒否、同じ通知の再送は1回だけ処理、順番が入れ替わっても状態を壊さない
- **自分のコードを外の目でレビューして見つけた欠陥**：最初の版は自分のテストを全部通っていたのに、「1つの照合キーで2つの注文が支払い済みになる」「同時に届いたリクエストで二重請求になる」などの欠陥がありました。再現→失敗するテストを先に書く→修正、の順で直し、記録を残しています（D-01〜D-06）
- **海外で実際に起きた事件からの設計**：XRPの「部分支払い」を悪用した攻撃（Bitfinexへの未遂、2024年1月）、名前だけ同じ偽のUSDT、シリコンバレー銀行の破綻でUSDCが約0.88ドルまで下がった件（2023年3月）、見た目の似たアドレスを紛れ込ませる詐欺（2025年12月に約5,000万USDTの被害）、Ethereumで7ブロックが巻き戻った件（2022年5月）、請求は通ったのに応答が届かないタイムアウト。それぞれをコードのルールとテストにしています（出典は英語の表にリンク）
- **CI**：GitHub Actionsで、変更のたびに全部のテストを自動で実行
- **テストが本当に失敗できるかの確認**：わざとバグを入れて（二重決済の防止を外す、返金の上限を緩めるなど）、テストがそれを見つけることを確かめています

本物のアカウント・APIキー・カード番号・ウォレット・お金は一切使っていません。カード網やブロックチェーンにも接続していません（何が本物で何が再現かは、冒頭に英語で明記しています）。
