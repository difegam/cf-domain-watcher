# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-11

### Added

- Registry lookup through the IANA RDAP bootstrap, with WHOIS fallback for TLDs without RDAP and
  WHOIS confirmation when RDAP reports a drop.
- Adaptive polling that follows the registry lifecycle: active, grace or redemption, pending
  delete and dropped.
- `info`, `monitor` and `watch` commands, with grouped, colourised terminal output and registrant
  details and nameservers from RDAP.
- Alerts for pending deletion, drops, re-registration, status changes and periodic heartbeats.
- Notification channels: ntfy or generic webhook, Slack, Discord, Resend and SMTP.
- Optional Cloudflare Registrar purchasing with dry-run default, sandbox mode, and tier, currency
  and first-year price safeguards.
- Settings from command-line flags, environment variables, `.env`, `*_FILE` secrets and Docker
  secrets.
- Hardened Docker image and Compose files: non-root UID, read-only filesystem, dropped
  capabilities and `no-new-privileges`.
- CI, release workflow publishing to PyPI and GHCR, and ruff, ty and prek tooling.

[0.1.0]: https://github.com/difegam/cf-domain-watcher/releases/tag/v0.1.0
