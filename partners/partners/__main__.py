"""Run one partner agent:  python -m partners <workout|diet|health> [--host 0.0.0.0] [--port N]

Settings come from the environment (see partners/README.md): PUBLIC_URL, HUB_URL, COLLECTOR_URL,
ROOT_URL, WORKOUT_URL, DIET_URL, HEALTH_URL, SCENARIO_TOKEN, PARTNER_LLM, OPENROUTER_API_KEY.
"""

from __future__ import annotations

import argparse
import logging
import os

import uvicorn

from .config import AGENT_IDS, Settings
from .server import build_app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m partners", description=__doc__.splitlines()[0])
    parser.add_argument("agent", choices=AGENT_IDS)
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # httpx logs every URL at INFO (build_app quiets the SDK's own DEBUG logs).
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = Settings.from_env(args.agent)
    uvicorn.run(
        build_app(settings),
        host=args.host,
        port=args.port or int(os.environ.get("PORT") or settings.port),
        access_log=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
