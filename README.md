# cf-domain-watcher

Monitor domains in the registry (RDAP, with WHOIS fallback) and get an email, webhook or both the
moment one drops. Optionally, register it with your Cloudflare account as soon as it's available,
never paying more than a limit you set.

- `monitor` checks the registry on a schedule and alerts you on every change: pending delete (with
  an estimated drop date), **dropped**, re-registered, and any other status change. It needs no
  Cloudflare account and never buys anything.
- `watch` does the same and also buys through the
  [Cloudflare Registrar API](https://developers.cloudflare.com/api/registrar/registrations/). It buys
  only when Cloudflare says the domain is `registrable`, the tier is `standard`, the currency matches
  and the first-year price is at or under `CFDW_MAX_PRICE`. It runs until each domain is bought, or
  a purchase fails or needs your action.
- `info` shows the registry status (status, expiry, registrar, and whether RDAP or WHOIS answered)
  and, if Cloudflare is configured, its availability, tier, price and the buy decision.

## Quick start: monitor only

No Cloudflare account needed. Set up one alert channel (see [Alerts](#alerts)), then:

```bash
uv sync
uv run cf-domain-watcher info example.com
CFDW_RESEND_API_KEY=re_... CFDW_EMAIL_FROM=onboarding@resend.dev CFDW_EMAIL_TO=you@example.org \
  uv run cf-domain-watcher monitor example.com
```

You get a "watcher started" message right away, then alerts only when something changes, plus a
weekly "still watching" message so you know it's alive.

## How long will this take?

An expired `.com` is not released straight away:

| Stage | Length | Watcher checks every |
| --- | --- | --- |
| Active | until expiry | 12 h |
| Auto-renew grace (registrar may renew or auction it) | 0–45 days | 1 h |
| Redemption (old owner can still restore it) | 30 days | 1 h |
| Pending delete | 5 days | 30 s |
| Dropped / not in registry | — | 30 s with `watch`, 1 h with `monitor` |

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

## How the registry is checked

- **RDAP first.** The RDAP server for each TLD comes from IANA's
  [bootstrap file](https://data.iana.org/rdap/dns.json), and the tool asks that server directly. A
  "not found" (HTTP 404) there means the domain isn't registered. (The `rdap.org` redirector isn't
  used because it also answers 404 for TLDs that have no RDAP server, such as `.de`.)
- **WHOIS fallback.** TLDs without RDAP (many ccTLDs, such as `.de` and `.es`) are queried over
  WHOIS on port 43, using the server that `whois.iana.org` names. Only clear "not registered"
  answers (`No match for`, `Status: free`, `NOT FOUND`, …) count as free. Anything unrecognised,
  such as a rate-limit message, is treated as an error and retried, never as "free". WHOIS servers
  rate-limit, so keep `CFDW_FAST_INTERVAL` at 60 or more for those TLDs.
- **Drop confirmation.** When RDAP says a registered domain is gone, WHOIS is asked for a second
  opinion before the **DROPPED** alert goes out. If WHOIS still shows it registered, the tool waits
  for the next check. If WHOIS can't answer, the alert is sent and says so.

## Alerts

| Event | Subject | Urgent |
| --- | --- | --- |
| Started | `watcher started` (domains, mode, intervals) | |
| Weekly | `still watching` (each domain's status) | |
| Status change | `<domain>: registry status` | |
| Pending delete | `PENDING DELETE: <domain> drops around <date>` (last change + 5 days) | yes |
| Dropped | `DROPPED: <domain> is available to register` | yes |
| Not registered at start | `<domain> is not registered` | |
| Re-registered | `<domain> was registered` | |
| `watch` only | buy decision changes (`BUY`, `OVER_LIMIT`, …), `bought`, `registration failed`, `action required` | outcomes |

Urgent alerts get `[URGENT]` in the email subject and `Priority: urgent` on ntfy. Every alert also
goes to the log (stderr). Use any combination of channels:

- **Webhook** (`CFDW_NOTIFY_URL`): the format follows the URL. `hooks.slack.com` gets Slack JSON,
  `discord.com` gets Discord JSON, and anything else (for example `https://ntfy.sh/<secret-topic>`)
  gets plain text.
- **Resend** (`CFDW_RESEND_API_KEY`, `CFDW_EMAIL_FROM`, `CFDW_EMAIL_TO`): create an API key at
  [resend.com/api-keys](https://resend.com/api-keys). To try it, use
  `onboarding@resend.dev` as the sender; it only delivers to your own Resend account address. To
  send to anyone else, [verify a domain](https://resend.com/domains) and use an address on it.
- **SMTP** (`CFDW_SMTP_*`, `CFDW_EMAIL_FROM`, `CFDW_EMAIL_TO`): any provider that supports STARTTLS
  on port 587.

`CFDW_EMAIL_TO` can list several addresses separated by commas; each one is validated at startup.

## Configuration

Copy `.env.example` to `.env` and fill it in. Every setting can also be an environment variable.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CFDW_CF_API_TOKEN` | — (`watch` needs it) | Cloudflare API token |
| `CFDW_CF_ACCOUNT_ID` | — (`watch` needs it) | Cloudflare account ID (32 hex characters) |
| `CFDW_MAX_PRICE` | — (`watch` needs it) | Highest first-year price to pay |
| `CFDW_CURRENCY` | `USD` | Currency of the limit; other currencies are never bought |
| `CFDW_DRY_RUN` | `true` | Report "would buy" instead of buying |
| `CFDW_CF_SANDBOX` | `false` | Use Cloudflare's Registrar sandbox (no real purchases) |
| `CFDW_YEARS` | `1` | Registration term |
| `CFDW_AUTO_RENEW` | `true` | Auto-renew once bought |
| `CFDW_SLOW_INTERVAL` / `CFDW_MEDIUM_INTERVAL` / `CFDW_FAST_INTERVAL` | `43200` / `3600` / `30` | Seconds between checks |
| `CFDW_HEARTBEAT_INTERVAL` | `604800` | Seconds between "still watching" messages; `0` = off |
| `CFDW_NOTIFY_URL` | — | ntfy, Slack or Discord webhook URL (`http://` or `https://`) |
| `CFDW_EMAIL_FROM`, `CFDW_EMAIL_TO` | — | Sender and comma-separated recipients (Resend and SMTP) |
| `CFDW_RESEND_API_KEY` | — | Resend API key (`re_…`) |
| `CFDW_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD` | — / `587` | SMTP server (STARTTLS) |
| `CFDW_DOMAINS` | — | Comma-separated domains; arguments on the command line win |
| `CFDW_MODE` | `monitor` | Docker Compose only: the command to run (`monitor` or `watch`) |
| `CFDW_<NAME>_FILE` | — | Read `CF_API_TOKEN`, `SMTP_PASSWORD`, `RESEND_API_KEY` or `NOTIFY_URL` from a file |

Empty values in `.env` count as unset.

## Usage

```bash
uv sync
uv run cf-domain-watcher info example.com
uv run cf-domain-watcher monitor example.com            # alerts only
uv run cf-domain-watcher watch example.com              # alerts + dry-run buying
uv run cf-domain-watcher watch example.com --no-dry-run --max-price 15   # armed
```

Test the whole purchase flow safely against the sandbox:

```bash
uv run cf-domain-watcher watch some-unused-name-123.com --sandbox --no-dry-run --max-price 50
```

### Docker

```bash
cp .env.example .env                  # then set CFDW_DOMAINS and an alert channel
docker compose up -d --build          # runs CFDW_MODE (default monitor) on CFDW_DOMAINS
docker compose logs -f
docker compose run --rm watcher info example.com
docker compose down                   # stop
```

Set `CFDW_DOMAINS` in `.env` to the domains to watch, separated by commas
(`CFDW_DOMAINS=a.com,b.de`). The default mode is `monitor`. To buy, set `CFDW_MODE=watch` plus the Cloudflare
settings, check the dry-run alerts, then set `CFDW_DRY_RUN=false` and run `docker compose up -d`
again.

The container is locked down: a non-root user, a read-only filesystem, all Linux capabilities
dropped and `no-new-privileges`. Logs rotate (3 files of 10 MB), so a long-running watcher can't
fill the disk. `.env` is passed at run time and excluded from the image by `.dockerignore`, so
credentials are never baked in. `.gitignore` keeps `.env` out of git; only `.env.example` is
tracked.

Restarts are safe. Cloudflare allows only one registration per domain, and a domain you already
bought checks as unavailable. When every domain is finished (bought, failed or needing your action),
the watcher stays idle instead of exiting, so `restart: unless-stopped` can't retry a failed
purchase. Read the alert, then stop the container.

### Secrets

Keep the Cloudflare token out of the environment with a Docker secret:

```bash
mkdir -p secrets && chmod 700 secrets
printf '%s' "$TOKEN" > secrets/cf_api_token && chmod 600 secrets/cf_api_token
docker compose -f compose.yaml -f compose.secrets.yaml up -d
```

The file is mounted at `/run/secrets/cfdw_cf_api_token` and read automatically. Outside Docker, point
`CFDW_CF_API_TOKEN_FILE` at any file. The same works for `CFDW_SMTP_PASSWORD_FILE`,
`CFDW_RESEND_API_KEY_FILE` and `CFDW_NOTIFY_URL_FILE` (a webhook URL contains its token). Trailing
whitespace is stripped and an empty file is an error. When a setting is given more than once the
order is: command-line flags, environment, `.env`, `*_FILE`, then `/run/secrets`. `secrets/` is in
`.gitignore` and `.dockerignore`.

`CFDW_MAX_PRICE` limits the first-year price only. With `CFDW_YEARS` above 1, later years cost the
renewal price on top.

## Development

Tooling follows [pixgen](https://github.com/difegam/pixgen): `ruff` (lint and format, config in
`ruff.toml`), [`ty`](https://docs.astral.sh/ty/) (type checker, config in `pyproject.toml`),
`pytest`, and [`prek`](https://github.com/j178/prek) git hooks. Install
[`just`](https://github.com/casey/just) for the shortcuts below, or use the `uv run` commands.

```bash
just init          # uv sync --all-groups and install the git hooks
just lint          # uv run ruff check --fix && uv run ruff format
just type-check    # uv run ty check
just test          # uv run pytest
just check         # uv run prek run --all-files (every hook: ruff, ty, codespell, uv-secure, …)
```
