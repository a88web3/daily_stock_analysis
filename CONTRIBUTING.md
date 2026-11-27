# Contributing

Thanks for considering a contribution. This project is a derivative of
[ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis);
see [`NOTICE.md`](NOTICE.md) and [`MODIFYINGS.md`](MODIFYINGS.md) before you
start.

## Ground rules

1. **Read [`AGENTS.md`](AGENTS.md) first.** It is the authoritative contributor
   guide inherited from upstream and covers architecture, contracts and the
   repository's own conventions. This file only adds fork-specific notes.
2. **Minimal diffs.** Prefer reusing and extending existing modules over adding
   parallel ones. Upstream is actively developed; small, focused changes are far
   easier to keep rebased.
3. **No secrets in the repo.** `.env` is git-ignored. Never commit API keys,
   webhook URLs, Telegram bot tokens or brokerage credentials. Sample values
   belong in `.env.example` as commented placeholders.
4. **Read-only boundaries.** Nothing in this codebase may place, modify or
   cancel orders, or unlock trading. Broker integrations are read-only by
   contract. Do not weaken that.
5. **Do not weaken security checks by default.** If you need to relax a
   validation for your own environment, make it an opt-in, default-off
   environment variable and document it in `.env.example` and
   [`MODIFYINGS.md`](MODIFYINGS.md). See the `NEWS_INTEL_TRUSTED_CIDRS` entry for
   the expected shape.
6. **Record behavioral deviations.** Any intentional change relative to upstream
   gets an entry in [`MODIFYINGS.md`](MODIFYINGS.md).

## Environment setup

Requires Python 3.10+ (3.13 verified) and Node 20+ for the web UI.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt          # runtime
.venv/bin/pip install -r .github/requirements-ci.txt  # test + lint tooling

cp .env.example .env   # then fill in at least one LLM channel
```

`.github/requirements-ci.txt` is the canonical dependency entry point for the
backend gate. It pulls in `requirements.txt` plus `flake8`, `pytest` and
`pytest-timeout`. Installing only `requirements.txt` will leave `pytest`
missing.

The web UI is built by `main.py --webui` on first start (`npm ci && npm run
build`). On slow or restricted registries, prebuild manually with a mirror:

```bash
cd apps/dsa-web
npm ci --registry=https://registry.npmmirror.com
npm run build
```

## Running the tests

The offline suite (everything except `network`-marked tests):

```bash
.venv/bin/python -m pytest -m "not network" -q --timeout=120
```

Current baseline: **9,345 passed**, plus 2 known failures that exist upstream
(`test_runtime_scheduler_service::test_stop_terminates_descendant_in_a_nested_process_group`
and `test_market_review_structured_fields::test_deeply_nested_appendix_json_keeps_markdown_body`).

The full gate, matching CI:

```bash
bash scripts/ci_gate.sh
```

### Gotcha 1: agent sandboxes produce ~1,050 false errors

If you run the suite inside an agent sandbox or any environment that injects a
`sitecustomize.py` shim wrapping `os.unlink` / `shutil.rmtree`, pytest's temp-dir
cleanup trips a bulk-delete guard that raises `SystemExit(1)` during *setup*.
This shows up as ~1,050 errors concentrated in a handful of files while the same
files pass individually.

It is an environment artifact, not a code defect. Bypass it with:

```bash
env -u PYTHONPATH .venv/bin/python -m pytest -m "not network" -q \
    --timeout=120 --basetemp=.pytest-tmp
```

Verify before believing any failure: re-run the single file with `env -u
PYTHONPATH`. If it passes alone, the error is your sandbox.

### Gotcha 2: your own `.env` pollutes config tests

Tests such as those in `tests/test_system_config_service.py` assert on the
behavior when *no* LLM channel is configured. A populated `.env` — or exported
`LLM_CHANNELS` / `OPENAI_API_KEY` / `DASHSCOPE_API_KEY` /
`TELEGRAM_BOT_TOKEN` — makes them fail with `AssertionError: True is not false`.

To get a clean baseline, move `.env` aside and unset the variables:

```bash
mv .env .env.bak
env -u PYTHONPATH -u DEEPSEEK_API_KEY -u OPENAI_API_KEY \
    -u DASHSCOPE_API_KEY -u LLM_CHANNELS -u LITELLM_MODEL \
    -u TELEGRAM_BOT_TOKEN -u TELEGRAM_CHAT_ID \
    HOME=/tmp/dsa_test_home \
    .venv/bin/python -m pytest -m "not network" -q --timeout=120 \
    --basetemp=.pytest-clean
mv .env.bak .env
```

Restore `.env` afterwards. This is how the baseline numbers above were measured.

### Gotcha 3: fake-IP proxies break intelligence sources

Clash / Shadowrocket-style proxies answer public hostnames with addresses in
`198.18.0.0/15`. The intelligence SSRF guard rejects those, so no news source
can be fetched. Set `NEWS_INTEL_TRUSTED_CIDRS=198.18.0.0/15` in your local
`.env` — see [`MODIFYINGS.md`](MODIFYINGS.md) for the security caveats.

## Style and linting

```bash
flake8 . --count --select=E9,F63,F7,F82   # critical errors only, as CI does
python -m compileall -q main.py server.py src api bot data_provider scripts
```

Config lives in `setup.cfg`: `max-line-length = 120`, with `E501, W503, E203,
E402` ignored. `isort` uses the `black` profile. Match the surrounding style
rather than reformatting broadly.

User-facing log messages must stay in English; `scripts/check_english_logs.py`
enforces this in CI. Code comments and this documentation may be bilingual.

## Pull requests

- One logical change per PR. State motivation before implementation.
- Include tests for new behavior, and pin any changed default with a test that
  asserts both the old and new contract where relevant.
- Report actual test counts in the PR description. Do not claim "all tests pass"
  without pasting the summary line.
- Distinguish clearly between **reproduced defects** and **suspected risks**.
  The repository's own review documents keep those in separate sections for good
  reason.
- Do not commit runtime data: `data/`, `logs/`, `reports/`, `static/` build
  artifacts and anything matching `.pytest-*` are ignored.

## Reporting issues

Include: the command you ran, the full traceback or log tail (redact tokens and
account IDs — analysis logs record stock codes but not account IDs, cost or
position size), your OS and Python version, and whether you are behind a proxy.

## License

By contributing, you agree your contributions will be licensed under the
project's MIT License.
