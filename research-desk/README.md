# NIFTY 50 options research desk

Research and paper trading only. It has no code path that can place an order or
read a funded account. It is separate from the trade-trigger web app in the
parent folder and shares nothing with it.

Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Set up

```bash
cd research-desk
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Verify

```bash
.venv/bin/python -m pytest          # offline, no network
.venv/bin/python -m niftydesk doctor  # live: fetches real NSE and Upstox data
```

`doctor` prints the exact URLs it used. Open them in a browser and compare the
NIFTY close yourself.

This repository is public. `data/` and `.env` are git-ignored; keep it that way.
