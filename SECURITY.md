# Security Policy

Costco Adjust is designed to be **local-first, self-hosted, and private by default**.

## Reporting a Vulnerability
If you discover a security or privacy issue, please **do not** post sensitive exploit details publicly on GitHub Issues or Reddit.

Instead, report it privately using **GitHub Security Advisories** (**Security -> Report a vulnerability** on this repository). If private reporting is not available, open a minimal issue asking for a private contact path without sharing exploit details.

## Security Design Principles
- **No Costco credentials stored:** Costco Adjust never asks for your Costco login, password, or session cookies.
- **No required external APIs:** Core OCR, receipt parsing, deal matching, and SQLite storage run locally on your machine.
- **Read-only update checks:** Daily GitHub release checks only read public version metadata and never download or execute remote code (opt out anytime via `CHECK_FOR_UPDATES=false`).
- **Safe remote access:** Do **not** expose this app directly to the public internet with router port forwarding or DDNS. Use a private VPN such as **Tailscale** (`tailscale serve`, tailnet only) and enable `APP_PASSWORD` / `API_KEY` if sharing access beyond your own devices.
- **Keep your data out of Git:** `.env`, `data/*.db`, and uploaded receipt images are git-ignored by default.
