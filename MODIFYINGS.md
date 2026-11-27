# Local Modifications (本 fork 相对上游的改动)

This repository is a derivative of
[ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)
(MIT License, Copyright (c) 2026 ZhuLinsen). See [`NOTICE.md`](NOTICE.md) for
the full attribution statement.

Upstream baseline: commit `a780a5b`
(`test(web): wait for async UI states in flaky page tests (#2671)`).

This file records every intentional behavioral deviation from upstream so that
downstream forks and contributors can reason about the delta without diffing the
whole tree.

---

## 1. `FUTU_INCLUDE_ETF` — accept ETF holdings in `--portfolio futu`

**Files:** `src/brokers/futu/portfolio.py`, `tests/test_futu_portfolio_service.py`,
`.env.example`

**Upstream behavior.** `_filter_stock_codes()` queried only
`SecurityType.STOCK` and kept positions whose resolved `stock_type` was exactly
`"STOCK"`. ETF, options, warrants and futures positions were all dropped.

**Why it changed.** An account holding only ETFs (for example `US.TQQQ`,
`US.SOXX`, `US.SOXL`) produced an empty analysis list, so
`--portfolio futu` silently analyzed nothing. There was no way to opt in.

**Fork behavior.** A new environment switch controls ETF classification:

| `FUTU_INCLUDE_ETF` | Behavior |
|--------------------|----------|
| unset or `true` (**fork default**) | Classify both `STOCK` and `ETF`; accept both |
| `false` / `0` / `no` / `off` | Query `STOCK` only — byte-for-byte upstream contract |

Accepted types are `{STOCK, ETF}` when enabled, `{STOCK}` when disabled. Every
other boundary is unchanged and still enforced:

- only `ACTIVE` + `REAL` + (`NORMAL` | `MASTER`) accounts are discovered
- only `LONG` positions; `SHORT` and unknown direction are skipped and counted
- zero-quantity rows skipped; non-finite or boolean quantities raise
- supported markets remain `US`, `HK`, `SH`, `SZ`; CN B-shares excluded
- unknown / missing static `stock_type` still raises rather than silently
  truncating; options (`DRVT`) and warrants stay excluded in both modes
- the integration remains read-only: no order placement, modification,
  cancellation or trade unlock

**Test coverage.** The upstream stocks-only guard test is pinned with
`FUTU_INCLUDE_ETF=false` so the original contract stays under test; a new test
covers the fork default and asserts that derivatives and zero-quantity rows are
still excluded. 34 tests pass.

**Migration note for upstream users.** This is a deliberate default change. If
you rely on the stocks-only contract, set `FUTU_INCLUDE_ETF=false`.

---

## 2. `NEWS_INTEL_TRUSTED_CIDRS` — opt-in CIDR allowlist for source validation

**Files:** `src/services/intelligence_service.py`, `.env.example`

**Upstream behavior.** `_validate_url()` rejected any intelligence source whose
hostname resolved to a non-global, private, loopback, link-local, reserved or
multicast address. This is a deliberate SSRF guard and it is correct for normal
networks.

**Problem encountered.** Local proxy tools using fake-IP DNS (Clash,
Shadowrocket and similar) answer public hostnames with addresses in
`198.18.0.0/15`, a range reserved by RFC 2544 for benchmarking. Every legitimate
public feed (`newsnow.busiyi.world`, `www.sec.gov`, …) therefore resolved into a
reserved range and was rejected, making the entire intelligence pool unusable on
such machines — even though the traffic actually egresses through the proxy to
the public internet.

**Rejected fix.** Hard-coding an exemption for `198.18.0.0/15`. That would
weaken the default security posture for every user, including those not behind a
fake-IP proxy.

**Fork behavior.** The exemption is explicit, configurable, and defaults to off:

| `NEWS_INTEL_TRUSTED_CIDRS` | Behavior |
|----------------------------|----------|
| unset or empty (**default**) | Upstream strict validation, unchanged |
| comma-separated CIDRs | Addresses inside a listed network are treated as reachable |

Implementation notes:

- parsed per call from the environment; invalid entries are logged and skipped,
  so a typo fails closed (the address stays blocked) rather than opening the
  range
- version-checked: an IPv4 CIDR never matches an IPv6 address and vice versa
- the allowlist affects only the IP-range check. All other validation is intact:
  absolute http(s) only, no embedded credentials, no `localhost`/`.local`,
  proxy env vars explicitly disabled during fetch, DNS re-validated at connect
  time, redirects refused, final post-redirect URL re-validated, `token`/`key`/
  `secret` query params scrubbed from error messages

**Security guidance.** Only add a network you have confirmed belongs to your own
proxy's fake-IP pool. Listing a wide range would re-open the SSRF guard the check
exists to provide.

**Test coverage.** 26 intelligence tests pass, including the private/loopback/
reserved rejection cases, with the variable unset.

---

## 3. `LLM_REQUEST_TIMEOUT_SECONDS` — per-request wall-clock cap for the fallback chain

**Files:** `src/analyzer.py`, `docs/LLM_CONFIG_GUIDE.md`

**Upstream behavior.** The main analysis path builds `generation_config` with
only `temperature` / `max_output_tokens`. The model-fallback loop reads
`generation_config.get("timeout")`, which is therefore always `None`, so no
per-request timeout reaches LiteLLM. With a cloud API that is fine (requests
finish in seconds). With a **local-first** route (e.g. an MLX / llama.cpp /
vLLM server) a slow or stalled deployment consumes the whole per-stock budget
(`PER_STOCK_TIMEOUT_SECONDS`, default 300) and the stock gets cancelled
instead of falling back to the cloud model.

**Fork behavior.** `_call_litellm()` injects `timeout =
LLM_REQUEST_TIMEOUT_SECONDS` (default **240**, `0` disables = upstream
behavior) into `generation_config` when the caller did not set one explicitly.
Callers that pass their own timeout are untouched.

**Failure semantics.** Request timeout raises inside the LiteLLM call, the
fallback loop catches it per model and proceeds to the next entry of
`LITELLM_MODEL → LITELLM_FALLBACK_MODELS`. Streaming is included: LiteLLM
enforces the timeout on the whole request, and mid-stream stalls end the
attempt rather than hanging.

**Measured basis (2026-11-27, M5 Max / 64 GB, 27B-4bit).** Healthy decode is
~11 tok/s; a realistic DSA prompt (~2.5k input / ~0.7k output tokens) finishes
in 60–90 s. 240 s therefore tolerates several-fold slowdown before handing off
to the cloud. Observed pathology: after ~3 days of uptime, decode degraded to
1.3–4.4 tok/s (APC / Metal accumulation); a service restart fully restored
speed while A/B testing ruled out the `--kv-bits 8` quantization. Operational
guidance (health probe, restart procedure, weekly refresh) is documented in
`docs/LLM_CONFIG_GUIDE.md` §4b.

---

## 4. `--portfolio futu-watchlist` — import Futu watchlist groups

**Files:** `src/brokers/futu/portfolio.py`, `main.py`

**Upstream behavior.** The only broker-driven stock list was real positions
(`--portfolio futu`). Users maintaining a watchlist inside the Futu app had to
duplicate it manually in `STOCK_LIST`.

**Fork behavior.** `load_futu_watchlist_codes()` reads security groups through
the read-only quote APIs `get_user_security_group` / `get_user_security`.
`FUTU_WATCHLIST_GROUPS` (comma-separated group names) selects the groups;
unset defaults to `特别关注`. An unknown group name fails explicitly and lists
the available groups rather than silently returning nothing.

**Boundary differences from position import.** Futu groups routinely contain
options, futures and template placeholders, so classification runs with
`strict=False`: unclassifiable or non-convertible codes are logged and skipped.
Position import keeps upstream's fail-fast contract unchanged (`strict=True`).
Same A/HK/US market scope, same `FUTU_INCLUDE_ETF` switch, read-only.

---

## 5. News/intelligence source defaults — freshness-audited feed set

**Files:** `src/services/intelligence_service.py`, `docs/intelligence-sources.md`

**Upstream defaults.** Three built-in templates were created enabled by default.

**Audit result (2026-11-27, this deployment).** Analysis loads the persisted
pool with a 3-day freshness filter (`published_at` not null, within window).
Measured against that contract: feeds without any date field in the payload
(including the retired upstream `cls-hot` hot-list and stock leaderboards)
contribute **zero** rows no matter how often they are fetched; sparse
announcement-grade feeds (HKEX, SEC) mostly fall outside the window. Several
replacements were verified live with reliable timestamps.

**Fork defaults.** `cls-hot` and `xueqiu-hotstock` are retired and automatically
**disabled** on bootstrap when an earlier deployment created them. Added to
defaults: 财联社快讯 / 财联社深度 / 富途快讯 / 财经快讯 (timetagged 7x24
flashes), CNBC Finance RSS (verified pubDates); HKEX stays a manual template.
Bootstrap behavior for enabled templates is unchanged; the retired-source
disable step is fork-only and idempotent.

**Invariant kept.** fail-open fetching, URL dedup, SSRF validation (see §2),
retention cleanup, and the rule that a dead source never blocks the analysis
pipeline.

---

## 6. Futu portfolio sync — mirror live margin account into the portfolio ledger

**Files:** `src/services/portfolio_futu_sync_service.py` (new),
`api/v1/endpoints/portfolio.py`, `api/v1/schemas/portfolio.py`,
`apps/dsa-web/src/{pages/PortfolioPage.tsx,api/portfolio.ts,types/portfolio.ts,locales/featureText.ts}`,
`tests/test_portfolio_futu_sync_service.py` (new)

**Upstream behavior.** The portfolio module (snapshot / manual entry / CSV
import / risk) derives positions only from locally recorded trades; the CSV
parser registry supports three A-share brokers. A Futu user saw an empty
portfolio page because nothing imported live Futu holdings into that ledger.

**Fork behavior.** `GET /portfolio/futu/status` lists live REAL accounts with
position counts; `POST /portfolio/futu/sync?account_id=…` mirrors the Futu
margin account (auto-selecting the funded one when unambiguous) into the
portfolio account as synthetic ledger rows tagged `note=futu:sync:*`:

- one `buy` trade per LONG stock/ETF position (quantity=live qty,
  price=live cost basis), stored under the **analysis symbol** (`TQQQ`, not
  `US.TQQQ`) so snapshot price lookup hits the daily-bar table;
- per-currency opening cash = live cash + mirrored position cost of that
  currency, so derived cash converges to the real Futu balance (negative
  financing legs stay visible in the returned `margin` block instead of
  corrupting the ledger);
- re-sync is idempotent: previous `futu:sync:*` rows are deleted first
  (replace-in-batch), then rewritten from live data;
- option symbols (Futu codes exceed the `String(16)` ledger column) and SHORT
  legs are **not** mirrored; they are returned in `skipped` with explicit
  reasons — no silent data loss.

Margin health data (total assets, buying power, maintenance margin,
per-currency cash including negative = financing) is returned live and shown
in a new WebUI card; it is never persisted, because the trade-derivation model
cannot represent borrowings faithfully. FX rates refresh after each sync.
Frontend: the Portfolio page gains a “Sync from Futu” action (disabled in the
all-accounts view per the existing write-scope guard), a sync-result panel with
margin card and skipped list, in zh/en.

---

## 7. Leveraged-ETF strategy templates (US market)

**Files:** `strategies/leveraged_etf_trend.yaml`, `strategies/volatility_target.yaml`,
`strategies/leveraged_bull_bear_rotation.yaml` (new), `tests/test_agent_frozen_context.py`

**Upstream behavior.** 15 built-in strategy templates, A-share oriented
(龙虎/龙头/情绪周期 etc.); no leveraged-ETF playbooks.

**Fork behavior.** Three additional templates in the same schema
(`load_skill_from_yaml` verified): trend-following with decay/capture-rate
gates, volatility targeting for position sizing, and a three-state
bull/defensive/cash rotation state machine. They encode the
never-recommend-DCA-into-3x rule and forbid shorting inverse ETFs inside
`instructions`. The desktop bundle inventory test now pins 18 templates.

---

## 8. Sponsor & affiliate cleanup (fork request)

All sponsor blocks, donation QR images (wechatpay / alipay / ko-fi / anspire
banner / stale xiaohongshu asset — all zero-references), and affiliate query
parameters (`?aff=`, `?share_code=`, `?reg=`, `?code=`, `?utm_source=github&utm_campaign=…`)
were removed from READMEs, docs, `.env.example` and the WebUI config-registry
descriptions. Trendshift/star-history honor badges and the author's official
contact section (email, Xiaohongshu QR + link, issue tracker) are kept.
`CHANGELOG.md` history entries are append-only upstream records and stay as-is.

---

## 9. Documentation

`docs/full-guide.md` carries the Futu holdings/watchlist contract (ETF switch,
strict semantics); `docs/LLM_CONFIG_GUIDE.md` §4b documents OpenAI-compatible
local servers (MLX / LM Studio / llama.cpp / vLLM) with the measured
performance baseline, health probe and restart guidance;
`docs/intelligence-sources.md` keeps upstream source-type documentation, with
this fork's default-set changes recorded here. `.env.example` documents every
new variable, and `README.md` carries a fork banner pointing to this file and
`NOTICE.md`. `docs/research-system-architecture.md` (new) maps every module's
functional boundary and data source for this research-system deployment,
including the LLM routing table, Futu integration surface, news feed audit,
decision-signal/backtest/risk wiring, and the operational runbook.

---

## 10. Not modified

The following were examined and deliberately left at upstream behavior:

- LiteLLM call semantics beyond the timeout injection (§3); JSON-repair retry
- market data provider priority and fallback chain
- notification channels (Telegram / WeCom / Feishu / email)
- report rendering, including currency labels and missing-value display
- screening, backtest, persistence and scheduling layers

Runtime configuration for a specific deployment (API keys, model ids, ports,
notification targets) lives in `.env`, which is git-ignored and not part of
this fork's code delta.

---

## Updating this file

When adding or reverting a behavioral change against upstream, record it here
with: the files touched, upstream behavior, motivation, the new behavior
including any switch and its default, preserved invariants, and test coverage.
Keep the entry factual; note rejected alternatives when they explain a design
choice.
