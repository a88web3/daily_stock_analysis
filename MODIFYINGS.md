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

## 3. Documentation

`docs/full-guide.md` (the Futu holdings-import contract paragraph) has been
updated to describe the `FUTU_INCLUDE_ETF` switch and the allowed security-type
set in both modes. `.env.example` documents both new variables, and
`README.md` carries a fork banner pointing to this file and `NOTICE.md`.

Unchanged upstream documents — including `AGENTS.md` and the rest of `docs/` —
still describe upstream behavior, since this fork's delta is limited to the two
switches above.

---

## 4. Not modified

The following were examined and deliberately left at upstream behavior:

- LLM routing, generation parameters and JSON-repair fallback
- market data provider priority and fallback chain
- notification channels (Telegram / WeCom / Feishu / email)
- report rendering, including currency labels and missing-value display
- screening, backtest, persistence and scheduling layers

Runtime configuration for a specific deployment (API keys, watchlist, ports,
notification targets) lives in `.env`, which is git-ignored and not part of this
fork's code delta.

---

## Updating this file

When adding or reverting a behavioral change against upstream, record it here
with: the files touched, upstream behavior, motivation, the new behavior
including any switch and its default, preserved invariants, and test coverage.
Keep the entry factual; note rejected alternatives when they explain a design
choice.
