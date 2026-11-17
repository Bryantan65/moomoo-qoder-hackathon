from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# TRADING_CONFIG_PATH lets the test suite pin its own safe config, independent of the deployed trading.json.
CONFIG_PATH = Path(os.environ.get("TRADING_CONFIG_PATH") or ROOT / "config" / "trading.json")
ENV_PATH = ROOT / ".env"


def _load_env_file() -> None:
    if not ENV_PATH.exists():
        return
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file()


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    root: Path
    config_path: Path
    db_path: Path
    account_id: str
    market_id: int
    account_type: int
    account_label: str
    allow_order_submission: bool
    require_human_approval: bool
    execution_mode: str
    automation_enabled: bool
    execution_adapter: str
    moomoo_bin: str
    agent_token: str
    control_token: str
    universe: tuple[str, ...] = ("SPY", "QQQ", "IWM")
    bar_timeframes: tuple[str, ...] = ("1d", "30m")
    raw: dict = field(default_factory=dict)

    @property
    def execution_enabled(self) -> bool:
        return (
            self.allow_order_submission
            and self.execution_mode in {"live", "paper"}
        )

    @property
    def delivery_enabled(self) -> bool:
        """Paper order delivery requires the execution gate, automation opt-in and paper mode."""
        return self.automation_enabled and self.allow_order_submission and self.execution_mode == "paper"


def load_settings() -> Settings:
    raw: dict = {}
    if CONFIG_PATH.exists():
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    account = raw.get("account", {})
    execution = raw.get("execution", {})
    universe = tuple(raw.get("universe", ["SPY", "QQQ", "IWM"]))

    account_id = os.environ.get("MOOMOO_ACCOUNT_ID") or account.get("default_account_id", "")
    market_id = int(os.environ.get("MOOMOO_MARKET_ID") or account.get("market_id", 100))
    allow_orders = _as_bool(os.environ.get("MOOMOO_ALLOW_ORDERS"), False) or bool(
        execution.get("allow_order_submission", False)
    )

    return Settings(
        root=ROOT,
        config_path=CONFIG_PATH,
        db_path=Path(os.environ.get("TRADING_DB_PATH", ROOT / "data" / "trading.db")),
        account_id=str(account_id),
        market_id=market_id,
        account_type=int(account.get("account_type", 2)),
        account_label=str(account.get("label", "")),
        allow_order_submission=allow_orders,
        require_human_approval=bool(execution.get("require_human_approval", True)),
        execution_mode=str(execution.get("mode", "dry_run")),
        automation_enabled=_as_bool(os.environ.get("EXECUTION_AUTOMATION"), bool(execution.get("automation_enabled", False))),
        execution_adapter=str(execution.get("adapter", "mcp_ticket")),
        moomoo_bin=os.environ.get("MOOMOO_BIN", "moomoo"),
        agent_token=os.environ.get("EXECUTION_AGENT_TOKEN", "").strip(),
        control_token=os.environ.get("CONTROL_TOKEN", "").strip(),
        universe=universe,
        raw=raw,
    )


settings = load_settings()
