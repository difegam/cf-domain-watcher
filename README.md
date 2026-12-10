# cf-domain-register

Watch a domain and register it with your Cloudflare account the moment it becomes available, never
paying more than a limit you set. Built for `bikefitting.com`, but works for any domain the
[Cloudflare Registrar API](https://developers.cloudflare.com/api/registrar/registrations/) supports.

- `info` shows the registry status (RDAP: status, expiry, registrar) and Cloudflare's availability,
  tier and price, plus what the watcher would decide.
- `watch` runs until each domain is bought, or a purchase fails or needs your action. It buys only
  when Cloudflare says the domain is `registrable`, the tier is `standard`, the currency matches and
  the first-year price is at or under `CFDR_MAX_PRICE`.

## How long will this take?

An expired `.com` is not released straight away:

| Stage | Length | Watcher checks every |
| --- | --- | --- |
| Active | until expiry | 12 h |
| Auto-renew grace (registrar may renew or auction it) | 0–45 days | 1 h |
| Redemption (old owner can still restore it) | 30 days | 1 h |
| Pending delete | 5 days | 30 s |
| Released / not in registry | — | 30 s |

So expect a release roughly 65–80 days after expiry, if the registrar doesn't renew or auction it
first. Professional drop-catch services (DropCatch, SnapNames, NameJet) race for good names at
deletion. A polling script will often lose that race, so place a backorder there too. If the domain
is yours, recovering it through the current registrar during grace or redemption is far more
reliable than catching it.

## Cloudflare prerequisites

1. An API token with the **Registrar Domains Admin** permission (account-scoped), and your account ID.
2. A default payment method in the dashboard (Billing → Payment info).
3. A default registrant contact and the accepted registration agreement (Domain Registration →
   Registrations). The watcher registers with these contacts.

Registrations are charged immediately and are **non-refundable**. The API can't buy premium domains.

## Configuration

Copy `.env.example` to `.env` and fill it in. Every setting can also be an environment variable.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CFDR_CF_API_TOKEN` | required | Cloudflare API token |
| `CFDR_CF_ACCOUNT_ID` | required | Cloudflare account ID |
| `CFDR_MAX_PRICE` | required | Highest first-year price to pay |
| `CFDR_CURRENCY` | `USD` | Currency of the limit; other currencies are never bought |
| `CFDR_DRY_RUN` | `true` | Report "would buy" instead of buying |
| `CFDR_CF_SANDBOX` | `false` | Use Cloudflare's Registrar sandbox (no real purchases) |
| `CFDR_YEARS` | `1` | Registration term |
| `CFDR_AUTO_RENEW` | `true` | Auto-renew once bought |
| `CFDR_SLOW_INTERVAL` / `CFDR_MEDIUM_INTERVAL` / `CFDR_FAST_INTERVAL` | `43200` / `3600` / `30` | Seconds between checks |
| `CFDR_NOTIFY_URL` | — | URL that gets a plain-text POST, e.g. `https://ntfy.sh/<secret-topic>` (Slack/Discord webhooks need JSON and won't work) |
| `CFDR_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_FROM`, `_TO` | — | Email alerts over STARTTLS |

You get an alert when the registry status changes, when the buy decision changes (for example
`OVER_LIMIT` or `BUY`), and when a purchase succeeds, fails or needs action. Logs go to stderr.

## Usage

```bash
uv sync
uv run cf-domain-register info bikefitting.com
uv run cf-domain-register watch bikefitting.com              # dry run
uv run cf-domain-register watch bikefitting.com --no-dry-run --max-price 15   # armed
```

Test the whole purchase flow safely against the sandbox:

```bash
uv run cf-domain-register watch some-unused-name-123.com --sandbox --no-dry-run --max-price 50
```

### Docker

```bash
docker compose up -d --build          # watches bikefitting.com (see compose.yaml)
docker compose logs -f
docker compose run --rm watcher info bikefitting.com
```

To arm it, set `CFDR_DRY_RUN=false` in `.env` and run `docker compose up -d` again.

Restarts are safe. Cloudflare allows only one registration per domain, and a domain you already
bought checks as unavailable. When every domain is finished (bought, failed or needing your action),
the watcher stays idle instead of exiting, so `restart: unless-stopped` can't retry a failed
purchase. Read the alert, then stop the container.

`CFDR_MAX_PRICE` limits the first-year price only. With `CFDR_YEARS` above 1, later years cost the
renewal price on top.

## Development

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
