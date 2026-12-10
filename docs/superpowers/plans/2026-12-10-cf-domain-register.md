# cf-domain-register Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Dockerised CLI that reports a domain's registry/Cloudflare status and watches it, buying it through the Cloudflare Registrar API when it becomes registrable at or below a configured price.

**Architecture:** Five small modules under `src/cf_domain_register/` — `config` (pydantic-settings), `rdap` (registry status over HTTP), `registrar` (wrapper over the `cloudflare` SDK + pure buy decision), `notify` (log/webhook/SMTP), `watcher` (per-domain polling loop) — wired together by a cyclopts `cli`. All network edges are injected so tests run with fakes and `httpx.MockTransport`.

**Tech Stack:** Python 3.14, uv, cyclopts 5, pydantic 2, pydantic-settings 2, cloudflare SDK 5 (`client.registrar` / `client.registrar_sandbox`), httpx, stdlib `logging`/`smtplib`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-10-cf-domain-register-design.md`

## Global Constraints

- Python `>=3.14`; `X | Y` unions; no `from __future__ import annotations`.
- Runtime deps already added: `cloudflare>=5.11.0`, `cyclopts>=5.7.3`, `httpx>=0.29.0`, `pydantic>=2.14.4`, `pydantic-settings>=2.16.4`. Add no other runtime deps.
- Env prefix `CFDR_`; `.env` file supported.
- `DRY_RUN` defaults to `true`. Never buy above `MAX_PRICE`; never call register twice for the same domain in one process.
- Buy only when `registrable is True`, `tier == "standard"`, `pricing.currency == CURRENCY`, `Decimal(pricing.registration_cost) <= MAX_PRICE`.
- Default intervals: slow `43200` s (active), medium `3600` s (expired / redemption), fast `30` s (pending delete / deleted / registration in progress).
- RDAP base: `https://rdap.org/domain/{domain}` (follow redirects).
- Logs go to stderr via stdlib `logging`, logger name `cf_domain_register`.
- Secrets (`CF_API_TOKEN`, `SMTP_PASSWORD`) are `SecretStr` and never logged.
- Git: repo has no commits and is on `main`. Task 1 creates branch `feat/watcher` before the first commit.

## Review Focus

1. **Cloudflare/RDAP transient errors (5xx, 429, timeouts) during `watch`** → the loop logs the error and retries next tick; it never exits. (Task 5 test `test_tick_survives_errors`.)
2. **`register()` raises or returns `pending`/`in_progress`** → never call `register` again; poll `registration_status` instead. (Task 5 test `test_register_called_once`.)
3. **RDAP unreachable vs. RDAP 404** → only a 404 means "deleted" (fast poll); a network error is "unknown" and changes nothing. (Task 2 test `test_fetch_rdap_network_error_raises`, Task 5 test `test_tick_survives_errors`.)
4. **Odd domain input** (`" BikeFitting.COM. "`) → normalised to `bikefitting.com` everywhere. (Task 1 test `test_normalize_domain`.)
5. **Domain missing from domain-check response** (Cloudflare omits malformed names) → treated as unavailable, no crash. (Task 3 test `test_check_missing_domain_is_unavailable`.)

---

### Task 1: Project scaffolding + settings

**Files:**
- Modify: `pyproject.toml` (dev group, pytest config, script entry point)
- Create: `src/cf_domain_register/config.py`, `tests/__init__.py`, `tests/test_config.py`, `.env.example`
- Modify: `.gitignore` (add `.env`)

**Interfaces:**
- Produces:
  - `class Settings(BaseSettings)` with fields (env names = `CFDR_` + upper name): `cf_api_token: SecretStr`, `cf_account_id: str`, `cf_sandbox: bool = False`, `max_price: Decimal`, `currency: str = "USD"`, `dry_run: bool = True`, `years: int = 1`, `auto_renew: bool = True`, `slow_interval: float = 43200`, `medium_interval: float = 3600`, `fast_interval: float = 30`, `notify_url: str | None = None`, `smtp_host: str | None = None`, `smtp_port: int = 587`, `smtp_user: str | None = None`, `smtp_password: SecretStr | None = None`, `smtp_from: str | None = None`, `smtp_to: str | None = None`. `model_config = SettingsConfigDict(env_prefix="CFDR_", env_file=".env", extra="ignore")`.
  - `def normalize_domain(domain: str) -> str` — strip whitespace, lowercase, strip trailing `.`.

- [ ] **Step 1:** `git checkout -b feat/watcher`. Run `uv add --dev pytest ruff`. In `pyproject.toml` set `[project.scripts] cf-domain-register = "cf_domain_register.cli:main"` and add `[tool.pytest.ini_options] testpaths = ["tests"]`.
- [ ] **Step 2: Write failing tests** in `tests/test_config.py`:

```python
def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("CFDR_CF_API_TOKEN", "tok")
    monkeypatch.setenv("CFDR_CF_ACCOUNT_ID", "acc")
    monkeypatch.setenv("CFDR_MAX_PRICE", "12.50")
    s = Settings(_env_file=None)
    assert s.max_price == Decimal("12.50")
    assert s.dry_run is True and s.cf_sandbox is False
    assert (
        s.currency == "USD"
        and s.slow_interval == 43200
        and s.medium_interval == 3600
        and s.fast_interval == 30
    )
    assert s.cf_api_token.get_secret_value() == "tok"


def test_normalize_domain():
    assert normalize_domain(" BikeFitting.COM. ") == "bikefitting.com"
```

- [ ] **Step 3:** Run `uv run pytest tests/test_config.py -v` → FAIL (import error).
- [ ] **Step 4:** Implement `config.py` per Interfaces. Write `.env.example` listing every `CFDR_*` variable with a comment (`CFDR_DRY_RUN=true`, `CFDR_MAX_PRICE=15`). Add `.env` to `.gitignore`.
- [ ] **Step 5:** Run `uv run pytest -v` → PASS.
- [ ] **Step 6: Commit** `git add -A && git commit -m "feat: project scaffolding and settings"` (include `docs/`).

### Task 2: RDAP lookup

**Files:**
- Create: `src/cf_domain_register/rdap.py`, `tests/test_rdap.py`

**Interfaces:**
- Produces:
  - `class RdapInfo(BaseModel)`: `domain: str`, `status: list[str]`, `expires_at: datetime | None`, `registrar: str | None`.
  - `def fetch_rdap(domain: str, http: httpx.Client) -> RdapInfo | None` — `GET https://rdap.org/domain/{domain}` with `follow_redirects=True`; returns `None` on HTTP 404; raises `httpx.HTTPError` on any other failure. `expires_at` from the `events` entry with `eventAction == "expiration"`; `registrar` from the entity with role `"registrar"`, vCard `fn` value.

- [ ] **Step 1: Write failing tests** using `httpx.Client(transport=httpx.MockTransport(handler))`. Fixture JSON (inline dict) mirrors the real response: `"status": ["client transfer prohibited"]`, `events: [{"eventAction": "expiration", "eventDate": "2026-12-14T13:39:26Z"}]`, `entities: [{"roles": ["registrar"], "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", "Key-Systems GmbH"]]]}]`.
  - `test_fetch_rdap_parses`: `status == ["client transfer prohibited"]`, `expires_at == datetime(2026, 12, 14, 13, 39, 26, tzinfo=UTC)`, `registrar == "Key-Systems GmbH"`.
  - `test_fetch_rdap_404_returns_none`: handler returns 404 → `None`.
  - `test_fetch_rdap_network_error_raises`: handler returns 503 → `pytest.raises(httpx.HTTPError)`.
- [ ] **Step 2:** `uv run pytest tests/test_rdap.py -v` → FAIL.
- [ ] **Step 3:** Implement per Interfaces.
- [ ] **Step 4:** `uv run pytest tests/test_rdap.py -v` → PASS.
- [ ] **Step 5: Commit** `feat: rdap lookup`.

### Task 3: Registrar wrapper + buy decision

**Files:**
- Create: `src/cf_domain_register/registrar.py`, `tests/test_registrar.py`

**Interfaces:**
- Consumes: `Settings` (Task 1).
- Produces:
  - `class Availability(BaseModel)`: `domain: str`, `registrable: bool`, `tier: str | None`, `reason: str | None`, `currency: str | None`, `price: Decimal | None`.
  - `class Decision(StrEnum)`: `BUY`, `UNAVAILABLE`, `PREMIUM`, `CURRENCY_MISMATCH`, `OVER_LIMIT`.
  - `def decide(a: Availability, max_price: Decimal, currency: str) -> Decision` — order: not registrable → `UNAVAILABLE` (unless `reason == "domain_premium"` or `tier == "premium"` → `PREMIUM`); tier premium → `PREMIUM`; currency differs → `CURRENCY_MISMATCH`; `price is None or price > max_price` → `OVER_LIMIT`; else `BUY`.
  - `class RegState(BaseModel)`: `state: str` (one of `pending, in_progress, action_required, blocked, succeeded, failed`), `completed: bool`, `error: str | None`, `context: dict | None`.
  - `class Registrar`: `__init__(self, client, account_id: str, sandbox: bool, years: int, auto_renew: bool)` where `client` is a `cloudflare.Cloudflare` (duck-typed; picks `client.registrar_sandbox` if `sandbox` else `client.registrar`).
    - `check(self, domains: list[str]) -> dict[str, Availability]` — calls `res.check(account_id=..., domains=domains)` in chunks of 20; every requested domain is present in the result (missing → `Availability(domain=d, registrable=False, reason="missing_from_response", ...)`).
    - `register(self, domain: str) -> RegState` — `res.registrations.create(account_id=..., domain_name=domain, years=..., auto_renew=...)`.
    - `status(self, domain: str) -> RegState` — `res.registration_status.get(domain, account_id=...)`.
  - `def make_registrar(settings: Settings) -> Registrar` — builds `Cloudflare(api_token=settings.cf_api_token.get_secret_value())`.

- [ ] **Step 1: Write failing tests:**
  - `test_decide` parametrised: standard/USD/`8.57` with max `10` → `BUY`; price `10` with max `10` → `BUY`; price `10.01` → `OVER_LIMIT`; currency `EUR` → `CURRENCY_MISMATCH`; tier `premium` → `PREMIUM`; registrable False reason `domain_premium` → `PREMIUM`; registrable False reason `domain_unavailable` → `UNAVAILABLE`.
  - `test_check_maps_sdk_response`: a fake client (`types.SimpleNamespace`) whose `registrar.check` returns an object with `.domains = [SimpleNamespace(name="a.com", registrable=True, tier="standard", reason=None, pricing=SimpleNamespace(currency="USD", registration_cost="8.57", renewal_cost="8.57"))]` → `check(["a.com"])["a.com"].price == Decimal("8.57")`.
  - `test_check_missing_domain_is_unavailable`: same fake returns empty `domains` → result for `"b.com"` has `registrable is False`.
  - `test_sandbox_uses_sandbox_resource`: fake with distinct `registrar` and `registrar_sandbox`; `sandbox=True` → only the sandbox `check` is called.
- [ ] **Step 2:** `uv run pytest tests/test_registrar.py -v` → FAIL.
- [ ] **Step 3:** Implement per Interfaces. `RegState` built from the SDK object's `state`, `completed`, `error.message` (if any), `context`.
- [ ] **Step 4:** `uv run pytest tests/test_registrar.py -v` → PASS.
- [ ] **Step 5: Commit** `feat: cloudflare registrar wrapper and buy decision`.

### Task 4: Notifications

**Files:**
- Create: `src/cf_domain_register/notify.py`, `tests/test_notify.py`

**Interfaces:**
- Consumes: `Settings`.
- Produces: `class Notifier`: `__init__(self, settings: Settings, http: httpx.Client)`; `send(self, subject: str, body: str) -> None` — always `logger.warning("%s: %s", subject, body)`; if `notify_url` → `http.post(notify_url, content=f"{subject}\n{body}", headers={"Title": subject})` (the `Title` header is what ntfy.sh uses); if `smtp_host` and `smtp_to` → `smtplib.SMTP(host, port)` + `starttls()` + `login()` (when `smtp_user` set) + `send_message(EmailMessage)`. Each channel's exception is caught and logged; `send` never raises.

- [ ] **Step 1: Write failing tests:**
  - `test_webhook_posts`: MockTransport records the request → URL equals `notify_url`, body contains subject and body.
  - `test_smtp_sends`: monkeypatch `smtplib.SMTP` with a fake recording `send_message` → one message, `["Subject"] == subject`, `["To"] == smtp_to`.
  - `test_send_never_raises`: webhook handler raises `httpx.ConnectError`, fake SMTP raises `OSError` → `send()` returns normally.
  - `test_no_channels_configured`: no url/smtp → no HTTP request made.
- [ ] **Step 2:** `uv run pytest tests/test_notify.py -v` → FAIL.
- [ ] **Step 3:** Implement per Interfaces.
- [ ] **Step 4:** `uv run pytest tests/test_notify.py -v` → PASS.
- [ ] **Step 5: Commit** `feat: log, webhook and smtp notifications`.

### Task 5: Watcher loop

**Files:**
- Create: `src/cf_domain_register/watcher.py`, `tests/test_watcher.py`

**Interfaces:**
- Consumes: `fetch_rdap`, `RdapInfo` (Task 2); `Registrar`, `decide`, `Decision`, `RegState` (Task 3); `Notifier` (Task 4); `Settings`.
- Produces:
  - `class Watcher`: `__init__(self, settings: Settings, registrar: Registrar, notifier: Notifier, rdap: Callable[[str], RdapInfo | None], sleep: Callable[[float], None] = time.sleep)`.
  - `tick(self, domains: list[str]) -> float` — one pass over active domains; returns seconds until next tick.
  - `run(self, domains: list[str]) -> None` — loops `tick` + `sleep` until every domain is done.
  - `done: set[str]` — domains whose registration reached `succeeded`, `failed` or `action_required`. A dry-run "would buy" does not finish a domain; it keeps watching and notifies only when the decision changes.

Per-domain behaviour in `tick` (state kept in dicts on the instance):
1. RDAP: `info = rdap(d)`; status key = `"deleted"` if `None` else `",".join(sorted(info.status))`. If key differs from last seen → `notifier.send(f"{d}: registry status", ...)` (first observation also notifies). Exception → log, key unchanged.
2. Interval for `d`: fast if key is `"deleted"` or contains `"pending delete"`, or a registration was submitted; medium if key contains `"redemption period"` or `"auto renew period"`, or `info.expires_at` is in the past; else slow. `tick` returns the smallest interval over active domains (unknown RDAP keeps the previous interval, slow on first tick).
3. Cloudflare: one `registrar.check(active_domains)` per tick (exception → log, skip step 4). `decision = decide(...)`; notify when the decision differs from last decision for `d`.
4. If `BUY` and not yet submitted: dry-run → notify `"would buy {d} for {price} {currency}"` (once per decision change, via step 3) and keep watching; else mark submitted **before** calling `registrar.register(d)`, then handle the `RegState`.
5. If submitted and not done: `state = registrar.status(d)` (on later ticks). Terminal handling: `succeeded` → notify "bought", add to `done`; `failed` → notify with error, add to `done`; `action_required` → notify with `context`, add to `done`; `pending/in_progress/blocked` → keep polling at fast interval.

- [ ] **Step 1: Write failing tests** with a `FakeRegistrar` (scripted `check` results / `register` / `status` returns, call counters), a `FakeNotifier` (list of subjects), a scripted `rdap` callable, `sleep=lambda s: None`:
  - `test_status_change_notifies_once`: same RDAP status for two ticks → one registry-status notification.
  - `test_interval_tiers`: status `["pending delete"]` → `tick` returns `30`; rdap `None` → `30`; `["redemption period"]` → `3600`; `["client transfer prohibited"]` with past `expires_at` → `3600`; same status with future `expires_at` → `43200`.
  - `test_dry_run_never_registers`: availability `BUY`, `dry_run=True` → `register` call count `0`, a notification contains `"would buy"`.
  - `test_buy_then_success`: `dry_run=False`, register returns `in_progress`, next tick status `succeeded` → `register` called once, `"bikefitting.com" in watcher.done`, a notification contains `"bought"`.
  - `test_register_called_once`: register raises `RuntimeError` → second tick does not call `register` again (calls `status`).
  - `test_over_limit_no_buy`: price `20`, max `15` → no register, one `OVER_LIMIT` notification across two ticks.
  - `test_action_required_stops`: register returns `action_required` → domain in `done`, notification sent.
  - `test_tick_survives_errors`: rdap raises `httpx.ConnectError` and `check` raises `RuntimeError` → `tick` returns a number, no exception.
  - `test_run_exits_when_all_done`: one domain that succeeds → `run` returns.
- [ ] **Step 2:** `uv run pytest tests/test_watcher.py -v` → FAIL.
- [ ] **Step 3:** Implement per Interfaces.
- [ ] **Step 4:** `uv run pytest -v` → all PASS.
- [ ] **Step 5: Commit** `feat: watcher loop with adaptive polling`.

### Task 6: CLI

**Files:**
- Create: `src/cf_domain_register/cli.py`, `src/cf_domain_register/__main__.py`, `tests/test_cli.py`
- Modify: `src/cf_domain_register/__init__.py` (remove the hello-world `main`)

**Interfaces:**
- Consumes: everything above.
- Produces: `app = cyclopts.App(name="cf-domain-register")`, `main() -> None` (calls `app()`), commands:
  - `info(*domains: str)` — prints per domain: RDAP status/expiry/registrar (or "not found in registry") and Cloudflare `registrable/tier/price currency/reason` plus the `decide` result against `max_price`. Read-only.
  - `watch(*domains: str, max_price: Decimal | None = None, dry_run: bool | None = None, sandbox: bool | None = None, verbose: bool = False)` — CLI values override settings (`settings.model_copy(update=...)`); logs the effective config (without secrets) and `DRY RUN`/`ARMED` loudly; then `Watcher(...).run(domains)`. cyclopts generates `--no-dry-run` automatically.
  - Logging set up in `main`: `logging.basicConfig(stream=sys.stderr, level=INFO, format="%(asctime)s %(levelname)s %(message)s")`.
  - Settings validation errors → print a one-line message naming the missing `CFDR_*` variables, exit code 2.
- [ ] **Step 1: Write failing tests:**
  - `test_help_lists_commands`: `app(["--help"], exit_on_error=False)` output (capsys) contains `info` and `watch`.
  - `test_watch_flags_override_settings`: monkeypatch `cf_domain_register.cli.Watcher` with a fake capturing settings; env sets `CFDR_DRY_RUN=true`, `CFDR_MAX_PRICE=15`; invoke `app(["watch", "x.com", "--no-dry-run", "--max-price", "9"])` → captured `dry_run is False`, `max_price == Decimal("9")`. Monkeypatch `make_registrar` to return a dummy.
- [ ] **Step 2:** `uv run pytest tests/test_cli.py -v` → FAIL.
- [ ] **Step 3:** Implement per Interfaces.
- [ ] **Step 4:** `uv run pytest -v` → PASS; `uv run cf-domain-register --help` shows both commands.
- [ ] **Step 5: Commit** `feat: cyclopts cli with info and watch`.

### Task 7: Docker + README

**Files:**
- Create: `Dockerfile`, `compose.yaml`, `.dockerignore`
- Modify: `README.md`

- [ ] **Step 1:** `Dockerfile`: builder `ghcr.io/astral-sh/uv:python3.14-bookworm-slim`, `uv sync --locked --no-dev` (deps layer first, then project); runtime `python:3.14-slim-bookworm`, copies `.venv`, non-root user, `ENTRYPOINT ["cf-domain-register"]`. `.dockerignore`: `.venv`, `.git`, `.env`, `__pycache__`, `tests`, `docs`.
- [ ] **Step 2:** `compose.yaml`: one service `watcher`, `build: .`, `env_file: .env`, `command: ["watch", "bikefitting.com"]`, `restart: unless-stopped`, `init: true`.
- [ ] **Step 3:** README: what it does; prerequisites (API token with *Registrar Domains Admin*, payment method, default address book entry, registrar agreement in the dashboard); config table (`CFDR_*`); usage (`info`, `watch`, Docker); arming (`CFDR_DRY_RUN=false`); restarts are safe (Cloudflare allows one registration per domain; a bought domain then checks as unavailable); sandbox testing; the .com expiry timeline (grace ≤45d → redemption 30d → pending delete 5d) and the advice to also place a drop-catch backorder.
- [ ] **Step 4:** Verify: `docker build -t cf-domain-register .` succeeds; `docker run --rm cf-domain-register --help` lists `info` and `watch`.
- [ ] **Step 5: Commit** `feat: docker image, compose and readme`.

### Task 8: End-to-end verification (manual, needs real credentials in `.env`)

- [ ] `uv run cf-domain-register info bikefitting.com cfdr-test-unused-7731.com` → RDAP shows Key-Systems + expiry 2026-12-14; second domain `registrable True`, a price, decision `BUY` or `OVER_LIMIT`.
- [ ] `CFDR_CF_SANDBOX=true uv run cf-domain-register watch cfdr-test-unused-7731.com --no-dry-run --max-price 50` → sandbox registration reaches `succeeded` (or a clear error if the token lacks sandbox access); notifications arrive on webhook/email.
- [ ] `docker compose up` (dry run) → logs show the registry status notification for bikefitting.com and the container keeps running.
