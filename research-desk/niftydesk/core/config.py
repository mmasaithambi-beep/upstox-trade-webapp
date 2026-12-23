"""Local settings. Secrets come only from the environment or a git-ignored .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class PaperAccount:
    """The pretend account every component plans for. No real account is connected."""

    capital: float = 500_000  # rupees
    # Shares of `capital`, agreed with the owner. Only the owner should change them.
    max_risk_per_trade: float = 0.02
    max_open_risk: float = 0.06  # all open positions together
    max_daily_loss: float = 0.02  # no new trades for the rest of the day
    max_drawdown: float = 0.10  # below the peak: stop until a person has reviewed


PAPER = PaperAccount()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    upstox_analytics_token: str | None = field(default=None, repr=False)
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = field(default=None, repr=False)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "desk.duckdb"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return {k.strip(): v.strip().strip("'\"") for k, v in pairs}


def load_settings(root: Path = ROOT) -> Settings:
    env = {**_read_env_file(root / ".env"), **os.environ}
    return Settings(
        data_dir=Path(env.get("NIFTYDESK_DATA_DIR") or root / "data"),
        upstox_analytics_token=env.get("UPSTOX_ANALYTICS_TOKEN") or None,
        telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=env.get("TELEGRAM_CHAT_ID") or None,
    )


def save_to_env_file(name: str, value: str, root: Path = ROOT) -> None:
    """Set one line of .env and leave every other line as it is."""
    path = root / ".env"
    lines = path.read_text().splitlines() if path.exists() else []
    lines = [x for x in lines if x.split("=", 1)[0].strip() != name]
    path.write_text("\n".join([*lines, f"{name}={value}"]) + "\n")
