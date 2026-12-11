# cf-domain-watcher

[![PyPI](https://img.shields.io/pypi/v/cf-domain-watcher)](https://pypi.org/project/cf-domain-watcher/)
[![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)](https://pypi.org/project/cf-domain-watcher/)
[![CI](https://github.com/difegam/cf-domain-watcher/actions/workflows/ci.yml/badge.svg)](https://github.com/difegam/cf-domain-watcher/actions/workflows/ci.yml)
[![MIT licence](https://img.shields.io/badge/license-MIT-yellow)](https://github.com/difegam/cf-domain-watcher/blob/main/LICENSE)

Monitor domain availability through RDAP and WHOIS, receive alerts when registry state changes,
and optionally register an available domain through the Cloudflare Registrar API.

The project has two modes:

- `monitor` checks the registry and sends alerts. It needs no Cloudflare account and never buys
  domains.
- `watch` also checks Cloudflare availability and can register domains automatically. It requires
  an account, API token, payment method, registrant contact and a first-year price limit.

## ✨ Highlights

- **Comprehensive registry coverage:** RDAP is tried first. WHOIS is used as a fallback for TLDs
  without RDAP, and a WHOIS confirmation is required when RDAP reports a drop.
- **Change-focused alerts:** Receive notifications for pending deletion, drops, re-registration,
  status changes and periodic "still watching" heartbeats.
- **Multiple notification channels:** Send alerts through ntfy or a generic webhook, Slack,
  Discord, Resend or SMTP.
- **Optional Cloudflare purchasing:** Start with a dry run, test safely in the Cloudflare sandbox,
  then deliberately arm real purchases.
- **Budget and tier safeguards:** A domain is bought only when Cloudflare reports it as registrable
  and standard tier, the currency matches and the first-year price is within the configured limit.
- **Hardened Docker deployment:** The container runs as a fixed non-root UID, uses a read-only
  filesystem, drops Linux capabilities and enables `no-new-privileges`.
- **Secret-friendly configuration:** Environment variables, `.env`, file-backed secrets and Docker
  secrets are supported.

> [!WARNING]
> Cloudflare registrations are charged immediately and are generally non-refundable. The Registrar
> API is in beta and cannot register premium domains or every TLD. Use `dry run` until you have
> verified the account, payment method and budget.

## 🚀 Quick Start

### Monitor without Cloudflare

You need Python 3.14 or newer, [`uv`](https://docs.astral.sh/uv/) and at least one alert channel.

```bash
cp .env.example .env
uv sync
uv run cf-domain-watcher info example.com

CFDW_RESEND_API_KEY=re_... \
CFDW_EMAIL_FROM=onboarding@resend.dev \
CFDW_EMAIL_TO=you@example.org \
  uv run cf-domain-watcher monitor example.com
```

Use `info` to inspect RDAP/WHOIS status and any Cloudflare availability data. Use `monitor` to
send alerts without buying anything.

On a terminal, `info` groups details by domain and highlights important states. Expiry dates are
red when expired and yellow within 30 days. Redirected output retains its plain-text format;
`NO_COLOR` disables terminal colours.

For registered domains, `info` also shows the registration date, nameservers and registrant
contact details returned by the authoritative RDAP registry. These may contain personal data and
are printed to the terminal. Fields not provided by the registry (including redacted or
registrar-only details) are shown as unavailable; registrar referrals are not followed. WHOIS
fallback does not provide these additional details.

The first heartbeat is `watcher started`. Later alerts are sent only for changes, plus a weekly
`still watching` message by default.

### Watch and buy through Cloudflare

```bash
uv sync
uv run cf-domain-watcher watch example.com
```

`watch` defaults to a dry run. It reports what it would buy but does not submit a registration.
Before an armed run, configure the Cloudflare account, token, payment method and registrant contact
as described in [Cloudflare Setup](#cloudflare-setup).

To test the complete purchase flow without spending money:

```bash
uv run cf-domain-watcher watch some-unused-name-123.com \
  --sandbox --no-dry-run --max-price 50
```

To arm real purchases:

```bash
uv run cf-domain-watcher watch example.com --no-dry-run --max-price 15
```

The purchase is final. Read the budget and Cloudflare setup warnings before using `--no-dry-run`.

## 🐳 Docker Compose

The included Compose file uses `CFDW_DOMAINS` for one or more comma-separated domains.

```bash
cp .env.example .env
# Set CFDW_DOMAINS, CFDW_MODE, and at least one alert channel.
docker compose up -d --build
docker compose logs -f
```

Monitor-only deployment:

```dotenv
CFDW_DOMAINS=example.com
CFDW_MODE=monitor
CFDW_NOTIFY_URL=https://ntfy.sh/your-secret-topic
```

Dry-run purchasing deployment:

```dotenv
CFDW_DOMAINS=example.com
CFDW_MODE=watch
CFDW_CF_API_TOKEN=cfut_...
CFDW_CF_ACCOUNT_ID=0123456789abcdef0123456789abcdef
CFDW_MAX_PRICE=15
CFDW_DRY_RUN=true
```

After checking the dry-run alerts, set `CFDW_DRY_RUN=false` and restart:

```bash
docker compose up -d
docker compose logs -f
```

Useful commands:

```bash
docker compose run --rm watcher info example.com
docker compose restart watcher
docker compose down
```

The container does not expose a network port. It only makes outbound registry and API requests.
It is built for a fixed UID/GID (`10001:10001`) and uses log rotation of three 10 MB files.

## Cloudflare Setup

A purchase requires:

- A Cloudflare account ID.
- A user API token with account-scoped **Registrar Domains** Edit permission.
- A default payment method.
- A default registrant contact and accepted Domain Registration Agreement.

### 1. Find the account ID

Open [Account home](https://dash.cloudflare.com/?to=/:account/home), then search for `Copy account ID`.
The ID is also shown under **Account Details** in Workers & Pages.

Put it in `.env` as `CFDW_CF_ACCOUNT_ID`.

### 2. Create an API token

Use a **user** API token, normally beginning with `cfut_`. Account-owned tokens beginning with
`cfat_` do not support the Registrar API yet in the compatibility matrix.

1. Open **My Profile > API Tokens**, or **Manage account > Settings > API credentials > API tokens**
   depending on the dashboard view.
2. Select **Create token** and **Start from scratch**.
3. Add an account policy:

   | Policy | Resources | Permission | Access |
   | --- | --- | --- | --- |
   | Account | Include only the target account | Registrar Domains | Edit |

   The API reference calls this permission `Registrar Domains Admin`. Read-only access can check
   availability but cannot buy.

4. Optionally set token expiration and an allowed client IP address.
5. Review the summary and create the token.
6. Copy the token immediately and store it as `CFDW_CF_API_TOKEN`.

### 3. Verify the token

```bash
curl "https://api.cloudflare.com/client/v4/user/tokens/verify" \
  --header "Authorization: Bearer <YOUR_TOKEN>"
```

A valid token reports `"status": "active"` and
`"This API Token is valid and active"`.

### 4. Configure payment and registrant contact

Replace `<ACCOUNT_ID>` with the account ID:

- [Payment method](https://dash.cloudflare.com/<ACCOUNT_ID>/billing/payment-info)
- [Domain registrations and registrant contact](https://dash.cloudflare.com/<ACCOUNT_ID>/domains/registrations)

The registrar uses the account's default payment method and default registrant contact.

### 5. Run a sandbox smoke test

```bash
uv run cf-domain-watcher info example.com
uv run cf-domain-watcher watch some-unused-name-123.com \
  --sandbox --no-dry-run --max-price 50
```

The first command displays registry and purchase data. The second exercises a registration workflow
against Cloudflare's sandbox, with no real charge.

Sources:

- [Create API token](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/)
- [Account-owned token compatibility](https://developers.cloudflare.com/fundamentals/api/get-started/account-owned-tokens/#compatibility-matrix)
- [Cloudflare Registrar API](https://developers.cloudflare.com/registrar/registrar-api/)
- [Create registration reference](https://developers.cloudflare.com/api/resources/registrar/subresources/registrations/methods/create/)
- [Find account and zone IDs](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/)

## 🔍 Registry and Polling Behavior

The polling interval adapts to the registry lifecycle:

| Stage | Typical length | Default interval |
| --- | --- | --- |
| Active | Until expiry | 12 hours |
| Auto-renew grace or redemption | 0–45 days combined | 1 hour |
| Pending delete | 5 days | 30 seconds |
| Dropped / not in registry | — | 30 seconds in `watch`, 1 hour in `monitor` |

An expired `.com` commonly becomes available roughly 65–80 days after expiry, if the registrar
does not renew or auction it. Release timing varies by TLD and registrar.

### RDAP

The tool obtains the authoritative RDAP bootstrap endpoint from IANA's
[RDAP DNS bootstrap file](https://data.iana.org/rdap/dns.json). An HTTP 404 means that the domain is
not registered. The `rdap.org` redirector is deliberately not used because it cannot distinguish
some TLDs without RDAP from truly unregistered names.

### WHOIS

TLDs without RDAP are queried through WHOIS on port 43. IANA's WHOIS service is used to discover
the TLD server. Only recognized "not registered" responses count as available; rate-limit and
unknown responses are treated as errors and retried.

WHOIS servers can rate-limit queries. Keep `CFDW_FAST_INTERVAL` at 60 seconds or more for TLDs
that rely on WHOIS.

### Drop confirmation

When RDAP reports a transition from registered to unregistered, the tool asks WHOIS for a second
opinion before sending a `DROPPED` alert:

- WHOIS says unregistered: send the drop alert.
- WHOIS says registered: wait and check again.
- WHOIS cannot answer: send the drop alert and include that the confirmation was unavailable.

Professional backorder services may catch valuable names before a polling tool. A drop-catcher,
registrar backorder or auction service can improve the odds, but it does not guarantee a purchase.
If the domain is yours, recover it through the current registrar during grace or redemption
instead of waiting for deletion.

## 🔔 Alerts

| Event | Subject or state | Urgent |
| --- | --- | --- |
| Started | `watcher started` | No |
| Weekly heartbeat | `still watching` | No |
| Registry status change | `<domain>: registry status` | No |
| Pending delete | `PENDING DELETE: <domain> drops around <date>` | Yes |
| Dropped | `DROPPED: <domain> is available to register` | Yes |
| Not registered at start | `<domain> is not registered` | No |
| Re-registered | `<domain> was registered` | No |
| `watch` buy decision | `BUY`, `OVER_LIMIT`, `PREMIUM`, and related states | Outcome-dependent |
| `watch` purchase | `bought`, `registration failed`, `action required` | Yes when needed |

Urgent email subjects include `[URGENT]`. ntfy notifications use `Priority: urgent`. Every alert is
also written to stderr.

Use any combination of channels:

- **Webhook:** Set `CFDW_NOTIFY_URL`. Slack and Discord incoming-webhook URLs receive formatted
  JSON. Any other HTTP(S) URL, including an ntfy topic, receives plain text.
- **Resend:** Set `CFDW_RESEND_API_KEY`, `CFDW_EMAIL_FROM` and `CFDW_EMAIL_TO`. Create a key at
  [resend.com/api-keys](https://resend.com/api-keys). The Resend onboarding sender only delivers to
  the account's own address. Verify a domain before sending to other recipients.
- **SMTP:** Set `CFDW_SMTP_HOST`, `CFDW_SMTP_PORT`, credentials, `CFDW_EMAIL_FROM` and
  `CFDW_EMAIL_TO`. The default port is 587 with STARTTLS.

`CFDW_EMAIL_TO` accepts comma-separated addresses.

## ⚙️ Configuration

Every setting can come from command-line arguments, environment variables or `.env`. Empty values
in `.env` are treated as unset.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CFDW_DOMAINS` | — | Comma-separated domains; Docker Compose and non-argument invocations use this |
| `CFDW_MODE` | `monitor` | Docker Compose command: `monitor` or `watch` |
| `CFDW_CF_API_TOKEN` | — | Cloudflare user API token |
| `CFDW_CF_ACCOUNT_ID` | — | Cloudflare account ID |
| `CFDW_MAX_PRICE` | — | Highest first-year price to pay |
| `CFDW_CURRENCY` | `USD` | Currency of the purchase limit |
| `CFDW_DRY_RUN` | `true` | Report would-buy decisions without buying |
| `CFDW_CF_SANDBOX` | `false` | Exercise Cloudflare's Registrar sandbox |
| `CFDW_YEARS` | `1` | Registration term, 1–10 years |
| `CFDW_AUTO_RENEW` | `true` | Enable auto-renew after purchase |
| `CFDW_SLOW_INTERVAL` | `43200` | Seconds while a domain is active |
| `CFDW_MEDIUM_INTERVAL` | `3600` | Seconds after expiry or during a redemption-like state |
| `CFDW_FAST_INTERVAL` | `30` | Seconds near release or pending deletion |
| `CFDW_HEARTBEAT_INTERVAL` | `604800` | Seconds between heartbeat messages; `0` disables them |
| `CFDW_NOTIFY_URL` | — | ntfy, Slack or Discord webhook URL |
| `CFDW_RESEND_API_KEY` | — | Resend API key |
| `CFDW_EMAIL_FROM` | — | Sender address |
| `CFDW_EMAIL_TO` | — | Comma-separated recipient addresses |
| `CFDW_SMTP_HOST` | — | SMTP server |
| `CFDW_SMTP_PORT` | `587` | SMTP STARTTLS port |
| `CFDW_SMTP_USER` | — | SMTP username |
| `CFDW_SMTP_PASSWORD` | — | SMTP password |
| `CFDW_<NAME>_FILE` | — | File-backed secret for supported secret fields |

Setting precedence is:

1. Command-line flags.
2. Environment variables.
3. `.env`.
4. `*_FILE` variables.
5. Docker or Pydantic secrets.

The supported file-backed fields are `CFDW_CF_API_TOKEN_FILE`, `CFDW_SMTP_PASSWORD_FILE`,
`CFDW_RESEND_API_KEY_FILE` and `CFDW_NOTIFY_URL_FILE`.

## 🔐 Docker Secrets

To keep the Cloudflare token out of `.env`, the environment and `docker inspect`, use the included
secret Compose overlay:

```bash
mkdir -p secrets
chmod 700 secrets
printf '%s' "$CLOUDFLARE_TOKEN" > secrets/cf_api_token
chmod 600 secrets/cf_api_token

docker compose -f compose.yaml -f compose.secrets.yaml up -d --build
```

The token is mounted at `/run/secrets/cfdw_cf_api_token` and read automatically. Other secret names
for the overlay are:

- `cfdw_smtp_password`
- `cfdw_resend_api_key`
- `cfdw_notify_url`

The `secrets/` directory is ignored by Git and Docker. Outside Docker, set the corresponding
`CFDW_<NAME>_FILE` variable to an absolute readable file path.

Trailing whitespace is stripped from file-backed values. Empty or unreadable secret files cause
configuration to fail explicitly.

## 💻 CLI Usage

```bash
uv sync
uv run cf-domain-watcher info example.com
uv run cf-domain-watcher monitor example.com
uv run cf-domain-watcher watch example.com
uv run cf-domain-watcher watch example.com --no-dry-run --max-price 15
```

Aliases:

```bash
uv run cf-domain-watcher --help
uv run cfdw --help
```

### Purchase lifecycle

After a registration is submitted, the watcher polls the workflow instead of submitting again.
Terminal states become `bought`, `registration failed` or `action required`.

When every domain is finished, the process stays idle instead of restarting failed registrations.
Stop the container or process, read the alert and resolve the underlying issue before restarting.
Cloudflare permits only one registration per domain, and a domain already bought is not available
to buy again.

`CFDW_MAX_PRICE` applies only to the first-year price. When `CFDW_YEARS` is greater than 1, later
years use the renewal price.

## 🩺 Troubleshooting

### Authentication errors

Verify that:

- The account ID is correct.
- The token is a user token beginning with `cfut_`.
- The account policy includes only the intended account.
- The permission is **Registrar Domains Edit**.
- The token has not expired or been restricted by an IP allowlist.

Run the token verification command above to confirm that the token itself is active.

### The token is valid but purchase checks fail

Confirm that:

- A default payment method is configured.
- A default registrant contact is configured.
- The domain is not premium.
- The TLD is supported by Cloudflare Registrar.
- The account and API endpoint support Registrar registration workflows.

Use `info` to show the registry source and Cloudflare decision without submitting a purchase.

### RDAP or WHOIS reports unexpected availability

- RDAP 404 normally means the domain is not registered.
- Unknown or rate-limited WHOIS responses are not treated as available.
- WHOIS lookups can be slower or inconsistent across TLD servers.
- `--fast` polling cannot be set below the positive interval validation.
- Increase `CFDW_FAST_INTERVAL` for WHOIS-heavy TLDs.

### Docker startup fails

Check that:

- `.env` exists or `CFDW_DOMAINS` is exported.
- The Docker Compose syntax is supported by the installed Docker Compose plugin.
- The secret file exists and is readable with UID/GID `10001:10001`.
- The host supports `no-new-privileges`.

Use `docker compose logs` and `docker compose config` to inspect startup and resolved configuration
before changing application settings.

## 📦 Releases

Stable tags in the form `vMAJOR.MINOR.PATCH` trigger the release workflow. The tag must match the
version in `pyproject.toml`; pre-release and mismatched tags are rejected. CI, the Python
distribution smoke tests and native amd64/arm64 image smoke tests must all pass before publishing.
The workflow publishes the wheel and source distribution to PyPI, and the multi-platform image as
`ghcr.io/difegam/cf-domain-watcher:vMAJOR.MINOR.PATCH` and `:latest`. It does not create a GitHub
Release. Notable changes are listed in the [changelog](https://github.com/difegam/cf-domain-watcher/blob/main/CHANGELOG.md).

Before the first release:

1. Create a GitHub Actions environment named `pypi` and configure any desired deployment
   protections.
2. In PyPI, add a [pending trusted publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
   for project `cf-domain-watcher`, owner `difegam`, repository `cf-domain-watcher`, workflow
   `release.yml` and environment `pypi`. A pending publisher does not reserve the project name.
   If the project already exists, configure a trusted publisher on that project instead.
3. After the first GHCR publication, make the package public in its GitHub package settings and
   verify that this repository has access. New GHCR packages are private by default.

Commit the version and lock-file changes before creating a matching tag. For example, for version
`0.1.0` on the intended release commit:

```bash
git tag v0.1.0
git push origin v0.1.0
```

PyPI releases cannot be replaced. If only one publication succeeds, inspect both registries and
the workflow logs before retrying. Publishing or rerunning an older release can move `latest` to
that older image.

## 🛠️ Development

The project uses Python 3.14, [`uv`](https://docs.astral.sh/uv/),
[`ruff`](https://docs.astral.sh/ruff/), [`ty`](https://docs.astral.sh/ty/), `pytest` and
`prek`.

Install [`just`](https://github.com/casey/just) for the shortcuts:

```bash
just init          # uv sync --all-groups and install git hooks
just lint          # fix lint issues and format
just type-check    # run the ty type checker
just test          # run pytest
just check         # run every configured prek hook
```

CI (`.github/workflows/ci.yml`) runs `prek` and `pytest`, which includes property-based tests that feed
random text to the domain, WHOIS and RDAP parsers, and builds the Docker image. Dependabot keeps the
SHA-pinned actions and digest-pinned base images current.

Without `just`:

```bash
uv sync --all-groups
uv run ruff check --fix
uv run ruff format
uv run ty check
uv run pytest
uv run prek run --all-files
```

## 📄 License

Released under the [MIT License](https://github.com/difegam/cf-domain-watcher/blob/main/LICENSE).
