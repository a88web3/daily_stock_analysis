# NOTICE

## Derivative work attribution

This repository is a **derivative work** of the open-source project
**daily_stock_analysis**, and is redistributed under the terms of its original
**MIT License**.

| | |
|---|---|
| Upstream project | [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis) |
| Upstream license | MIT License |
| Upstream copyright | Copyright (c) 2026 ZhuLinsen |
| Baseline commit | `a780a5b` — *test(web): wait for async UI states in flaky page tests (#2671)* |
| This repository | `a88web3/daily_stock_analysis` |
| Distribution form | Independent repository (upstream commit history not retained) |

The full text of the upstream MIT License is preserved unmodified in
[`LICENSE`](LICENSE), including the original copyright line
`Copyright (c) 2026 ZhuLinsen`, as required by the license terms.

Because this repository is published independently rather than as a GitHub fork,
the upstream commit history is not present here. This notice, together with
[`MODIFYINGS.md`](MODIFYINGS.md), exists to make the derivation and the local
delta explicit and traceable.

## What changed relative to upstream

All intentional behavioral deviations are itemized in
[`MODIFYINGS.md`](MODIFYINGS.md). Summary:

1. **`FUTU_INCLUDE_ETF`** — `--portfolio futu` accepts ETF holdings by default;
   set to `false` to restore the upstream stocks-only contract.
2. **`NEWS_INTEL_TRUSTED_CIDRS`** — opt-in, default-empty CIDR allowlist for the
   intelligence-source SSRF check, so that proxy environments using fake-IP DNS
   can reach legitimate public feeds without weakening the default validation.

Everything else — including the upstream copyright notice, license text,
third-party notices and the original source structure — is unchanged.

## Third-party components

Upstream bundles software derived from other projects. Those attributions are
preserved in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and remain in
force for this repository.

## Disclaimer

This project produces AI-generated stock research and decision-support reports.
It is **not** investment advice, and it is **not** a trading system: it does not
place, modify or cancel orders. Analysis quality depends on upstream data-source
availability and on the configured language model, neither of which is
guaranteed. Verify independently before acting on any output.
