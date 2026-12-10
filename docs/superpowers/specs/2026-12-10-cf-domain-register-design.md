# cf-domain-register — design (short)

Size: small project. After approval, this doc is committed as
`docs/superpowers/specs/2026-12-10-cf-domain-register-design.md`, then an implementation plan follows.

## Step 0 — setup (requested by user, runs first after approval)
- Cloudflare agent setup (from developers.cloudflare.com/agent-setup/prompt.md, Claude Code path):
  `claude plugin marketplace add cloudflare/skills` → `claude plugin install cloudflare@cloudflare`
  → user runs `/reload-plugins`. The optional `cf` CLI step is skipped (user's choice).
- `uv add cloudflare` (official Python SDK; it covers `registrar/domain-check`, `registrar/registrations`, and a
  **`registrar-sandbox`** for safe purchase testing). Plus `uv add cyclopts pydantic pydantic-settings httpx`
  (httpx only for RDAP; the SDK already depends on it).

## Context / why
bikefitting.com (registrar Key-Systems GmbH, RDAP expiry **2026-12-14**) is expected not to be renewed and the
owner's registrar account is inaccessible. We want to grab it with our own Cloudflare account the moment it becomes
registrable, never paying more than a configured limit. The tool is generic (any domain(s)), runs unattended in Docker
for months (a .com takes ~65–80 days from expiry to drop: grace ≤45d → redemption 30d → pending delete 5d).

## Goals
- `info <domain>...`: show RDAP status/expiry/registrar + Cloudflare availability, tier and price.
- `watch <domain>...`: long-running loop; buy via Cloudflare when `registrable` and `tier == standard` and
  `registration_cost <= MAX_PRICE` (and currency matches).
- Notify on status change, purchase success/failure, and `action_required`: logs always, optional webhook, optional SMTP email.

## Non-goals / anti-goals
- No drop-catch racing infra, no premium/auction buying (Cloudflare API doesn't support premium).
- No DB, no web UI, no plugin architecture. Keep it pixgen-style but much smaller.
- Anti-goal: ever buying above MAX_PRICE, or buying twice.

## Approaches considered
- **Long-running loop in a container (picked)**: adaptive polling, state in memory, `restart: unless-stopped`.
- One-shot + host cron: rejected — needs a state file for change alerts and can't speed up near the drop.

## Design
**Stack:** Python 3.14, uv, cyclopts (CLI), pydantic + pydantic-settings, `cloudflare` SDK, httpx (RDAP),
stdlib logging/smtplib. Dockerfile
(uv official image, multi-stage) + `compose.yaml`.

**Layout** (`src/cf_domain_register/`):
- `config.py` — `Settings(BaseSettings)`, env prefix `CFDR_`, `.env` support:
  `CF_API_TOKEN: SecretStr`, `CF_ACCOUNT_ID`, `MAX_PRICE: Decimal`, `CURRENCY="USD"`, `DRY_RUN=True`,
  `YEARS=1`, `AUTO_RENEW=True`, `SLOW_INTERVAL=12h`, `MEDIUM_INTERVAL=1h`, `FAST_INTERVAL=30s`,
  `NOTIFY_URL: str|None`, `SMTP_HOST/PORT/USER/PASSWORD/FROM/TO: ...|None`.
- `rdap.py` — `get_rdap(domain)` via `https://rdap.org/domain/{d}` (bootstrap redirect → works for any TLD);
  returns pydantic model: `status: list[str]`, `expires_at`, `registrar`, or "not found" (404 = deleted).
- `registrar.py` — small wrapper over the `cloudflare` SDK (`Cloudflare(api_token=...)`): `check(domains)`
  (domain-check), `register(domain)` (registrations create: `domain_name`, `years`, `auto_renew`, account default
  contacts), `registration_status(domain)`. Exact SDK method names verified via Context7/SDK source at build time.
  Setting `CF_SANDBOX=false`; when true it targets the `registrar_sandbox` resources so a full buy can be tested.
- `notify.py` — `notify(settings, subject, body)`: log + POST text to `NOTIFY_URL` if set + SMTP email if set.
  Notification failures are logged, never crash the loop.
- `watcher.py` — the loop (per domain): RDAP → notify on status change; interval = FAST if status contains
  `pending delete`/`redemption period` ends or RDAP 404, else SLOW; Cloudflare check every tick;
  if buyable and price ≤ max → (dry-run: notify "would buy") else register, then poll registration-status until
  terminal; `succeeded`/`failed`/`action_required` → notify and stop watching that domain.
  Price over limit or premium → notify once, keep watching.
- `cli.py` — cyclopts `App` with `info`, `watch` (`--max-price`, `--dry-run/--no-dry-run` override settings), `-v`.

**My calls (correct me):** `DRY_RUN` defaults to true (registrations are non-refundable; you flip it to arm);
one MAX_PRICE for all watched domains; `AUTO_RENEW=true` once bought; contacts come from the Cloudflare
account's default address book.

**Prerequisites (README):** API token with *Registrar Domains Admin*; payment method + default address book entry
+ accepted registrar agreement in the Cloudflare dashboard. Suggest a parallel backorder at a drop-catch service and
contacting Key-Systems/the reseller if the domain is yours.

## Verification
- `uv run pytest`: unit tests for the buy decision (registrable/tier/price/currency/dry-run) and RDAP/Cloudflare
  parsing using `httpx.MockTransport` — no real network.
- `uv run cf-domain-register info bikefitting.com example-unused-name-xyz.com` against the real APIs (read-only).
- `CF_SANDBOX=true DRY_RUN=false` end-to-end buy against the Cloudflare registrar sandbox (if the token has access).
- `docker compose up` with `DRY_RUN=true` on an available cheap domain → logs + webhook (ntfy.sh) + email show
  "would buy at $X". Never test a real purchase except deliberately.

## Left to the builder
Exact log format, retry/backoff on transient HTTP errors (simple: log and retry next tick), Dockerfile details.
