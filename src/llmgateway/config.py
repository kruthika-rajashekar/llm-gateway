"""Settings, read from environment variables or a .env file in the project folder.

Nothing secret is written in the code. Copy .env.example to .env and fill it in.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_env_file(path: Path = PROJECT_ROOT / ".env") -> None:
    """Load KEY=value lines from .env into the environment (without overwriting real env vars)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8080
    database_url: str = ""                     # empty -> local SQLite file
    sqlite_path: str = str(PROJECT_ROOT / "gateway.db")
    provider_order: list = field(default_factory=lambda: ["gemini", "openai", "demo"])
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    request_timeout: float = 20.0
    allow_simulated_failures: bool = True      # lets you demo fallback on your own computer
    timezone_offset_minutes: int = 330         # daily limits reset at midnight IST
    circuit_failure_threshold: int = 3
    circuit_cooldown_seconds: int = 60
    # Example prices in US dollars per 1 million tokens. Check the providers' pricing pages and update.
    prices: dict = field(default_factory=lambda: {
        "gemini": (0.30, 2.50),
        "openai": (0.15, 0.60),
        "demo": (0.0, 0.0),
    })

    @property
    def uses_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://"))


def get_settings() -> Settings:
    load_env_file()
    order = [p.strip().lower() for p in os.environ.get("PROVIDER_ORDER", "gemini,openai,demo").split(",") if p.strip()]
    return Settings(
        host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
        port=_int("GATEWAY_PORT", 8080),
        database_url=os.environ.get("DATABASE_URL", "").strip(),
        sqlite_path=os.environ.get("SQLITE_PATH", str(PROJECT_ROOT / "gateway.db")),
        provider_order=order,
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        openai_api_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        openai_model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip(),
        request_timeout=_float("REQUEST_TIMEOUT_SECONDS", 20.0),
        allow_simulated_failures=_bool("ALLOW_SIMULATED_FAILURES", True),
        timezone_offset_minutes=_int("TIMEZONE_OFFSET_MINUTES", 330),
        circuit_failure_threshold=_int("CIRCUIT_FAILURE_THRESHOLD", 3),
        circuit_cooldown_seconds=_int("CIRCUIT_COOLDOWN_SECONDS", 60),
        prices={
            "gemini": (_float("GEMINI_PRICE_INPUT", 0.30), _float("GEMINI_PRICE_OUTPUT", 2.50)),
            "openai": (_float("OPENAI_PRICE_INPUT", 0.15), _float("OPENAI_PRICE_OUTPUT", 0.60)),
            "demo": (0.0, 0.0),
        },
    )
