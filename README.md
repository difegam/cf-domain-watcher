# cf-domain-watcher

Watch a domain and register it with your Cloudflare account the moment it becomes available, never
paying more than a limit you set. Works for any domain the
[Cloudflare Registrar API](https://developers.cloudflare.com/api/registrar/registrations/) supports.

- `info` shows the registry status (RDAP: status, expiry, registrar) and Cloudflare's availability,
  tier and price, plus what the watcher would decide.
- `watch` runs until each domain is bought, or a purchase fails or needs your action. It buys only
  when Cloudflare says the domain is `registrable`, the tier is `standard`, the currency matches and
  the first-year price is at or under `CFDW_MAX_PRICE`.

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

## Cloudflare setup

You need four things from Cloudflare: your account ID, an API token, a payment method and a default
registrant contact. Registrations are charged immediately and are **non-refundable**. The API can't
buy premium domains. The Registrar API is in beta, and not every TLD can be registered through it
yet.

### 1. Find your account ID

Either of these works:

- Open [Account home](https://dash.cloudflare.com/?to=/:account/home), press **Search** (or
  `Cmd/Ctrl + K`), type `Copy account ID` and select the result.
- Go to **Workers & Pages** and use the copy button next to **Account ID** under **Account Details**.

Put it in `.env` as `CFDW_CF_ACCOUNT_ID`.

### 2. Create a user API token

Use a **user** API token (it starts with `cfut_`). Cloudflare's
[compatibility matrix](https://developers.cloudflare.com/fundamentals/api/get-started/account-owned-tokens/#compatibility-matrix)
says account-owned tokens (`cfat_…`) don't support the Registrar API yet.

1. Open the API tokens page. Which path you see depends on your dashboard:
   - **Classic view:** **My Profile** > **API Tokens**
     ([direct link](https://dash.cloudflare.com/profile/api-tokens)).
   - **New Settings view:** **Manage account** > **Settings** (or your profile icon > **Settings**),
     then **User settings** > **API credentials** > **API tokens**.
2. Select **Create token**.
3. Name it, for example `cf-domain-watcher`.
4. Select **Start from scratch**, then **Start with an Account policy**.
5. Set up the policy:

   | Policy | Resources | Permission | Access |
   | --- | --- | --- | --- |
   | Account | **Include** your account (not "All accounts") | **Registrar Domains** | **Edit** |

   The API reference calls this permission `Registrar Domains Admin`. **Read** can check
   availability but can't buy.
6. Optional but recommended:
   - **Token expiration:** a date after you expect the domain to drop. For a `.com` that's about 80
     days after its expiry date, which `info` shows.
   - **Client IP address filtering:** **Allow** only the public IP of the machine running the
     watcher.
7. Select **Continue to summary**, check the **Summary** tab, then select **Create token**.
8. Copy the token now, because Cloudflare shows it only once. Put it in `.env` as
   `CFDW_CF_API_TOKEN`. Never commit `.env`; it's already in `.gitignore` and `.dockerignore`.

### 3. Verify the token

```bash
curl "https://api.cloudflare.com/client/v4/user/tokens/verify" \
  --header "Authorization: Bearer <YOUR_TOKEN>"
```

A working token returns `"status": "active"` and "This API Token is valid and active".

### 4. Payment method and registrant contact

Replace `<ACCOUNT_ID>` in these links with your account ID:

- Add a default payment method at `https://dash.cloudflare.com/<ACCOUNT_ID>/billing/payment-info`.
- Set a default registrant contact and accept the Domain Registration Agreement at
  `https://dash.cloudflare.com/<ACCOUNT_ID>/domains/registrations`.

The watcher registers domains with these contacts and charges that payment method.

### 5. Smoke test

```bash
uv run cf-domain-watcher info example.com
uv run cf-domain-watcher watch some-unused-name-123.com --sandbox --no-dry-run --max-price 50
```

The first command shows registry status, Cloudflare's price and the buy decision. The second runs
a full purchase against Cloudflare's Registrar sandbox, so nothing is charged. An authentication
error means the token is missing **Registrar Domains** > **Edit**, or the account ID is wrong.

Sources: [Create API token](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/),
[Account API tokens](https://developers.cloudflare.com/fundamentals/api/get-started/account-owned-tokens/),
[Registrar API](https://developers.cloudflare.com/registrar/registrar-api/),
[Create Registration reference](https://developers.cloudflare.com/api/resources/registrar/subresources/registrations/methods/create/),
[Find account and zone IDs](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/).

## Configuration

Copy `.env.example` to `.env` and fill it in. Every setting can also be an environment variable.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CFDW_CF_API_TOKEN` | required | Cloudflare API token |
| `CFDW_CF_ACCOUNT_ID` | required | Cloudflare account ID |
| `CFDW_MAX_PRICE` | required | Highest first-year price to pay |
| `CFDW_CURRENCY` | `USD` | Currency of the limit; other currencies are never bought |
| `CFDW_DRY_RUN` | `true` | Report "would buy" instead of buying |
| `CFDW_CF_SANDBOX` | `false` | Use Cloudflare's Registrar sandbox (no real purchases) |
| `CFDW_YEARS` | `1` | Registration term |
| `CFDW_AUTO_RENEW` | `true` | Auto-renew once bought |
| `CFDW_SLOW_INTERVAL` / `CFDW_MEDIUM_INTERVAL` / `CFDW_FAST_INTERVAL` | `43200` / `3600` / `30` | Seconds between checks |
| `CFDW_NOTIFY_URL` | — | URL that gets a plain-text POST, e.g. `https://ntfy.sh/<secret-topic>` (Slack/Discord webhooks need JSON and won't work) |
| `CFDW_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_FROM`, `_TO` | — | Email alerts over STARTTLS |

You get an alert when the registry status changes, when the buy decision changes (for example
`OVER_LIMIT` or `BUY`), and when a purchase succeeds, fails or needs action. Logs go to stderr.

## Usage

```bash
uv sync
uv run cf-domain-watcher info example.com
uv run cf-domain-watcher watch example.com              # dry run
uv run cf-domain-watcher watch example.com --no-dry-run --max-price 15   # armed
```

Test the whole purchase flow safely against the sandbox:

```bash
uv run cf-domain-watcher watch some-unused-name-123.com --sandbox --no-dry-run --max-price 50
```

### Docker

```bash
docker compose up -d --build          # watches CFDW_DOMAIN from .env
docker compose logs -f
docker compose run --rm watcher info example.com
```

Set `CFDW_DOMAIN` in `.env` to the domain to watch. To watch several, edit `command` in
`compose.yaml`. To arm it, set `CFDW_DRY_RUN=false` in `.env` and run `docker compose up -d` again.

Restarts are safe. Cloudflare allows only one registration per domain, and a domain you already
bought checks as unavailable. When every domain is finished (bought, failed or needing your action),
the watcher stays idle instead of exiting, so `restart: unless-stopped` can't retry a failed
purchase. Read the alert, then stop the container.

`CFDW_MAX_PRICE` limits the first-year price only. With `CFDW_YEARS` above 1, later years cost the
renewal price on top.

## Development

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
