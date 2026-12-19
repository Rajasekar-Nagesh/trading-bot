"""Shared helpers: settings, .env, OpenAlgo client, logging."""
from __future__ import annotations

import logging
import os
import sys
try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.10 (Ubuntu 22.04)
    import tomli as tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_settings(path: Path | None = None) -> dict:
    with open(path or HERE / "settings.toml", "rb") as f:
        return tomllib.load(f)


def load_env(path: Path | None = None) -> None:
    """Minimal .env loader (KEY=VALUE lines). Real env vars win."""
    p = path or HERE / ".env"
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def get_logger(name: str = "bot") -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        log.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        (HERE / "logs").mkdir(exist_ok=True)
        fh = logging.FileHandler(HERE / "logs" / "bot.log")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(fh)
        log.addHandler(sh)
    return log


def make_client():
    """OpenAlgo client from .env settings."""
    from openalgo import api  # pip install openalgo

    key = os.environ.get("OPENALGO_API_KEY", "")
    host = os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000")
    if not key:
        raise SystemExit("OPENALGO_API_KEY is missing. Copy .env.example to .env and fill it in.")
    return api(api_key=key, host=host)
