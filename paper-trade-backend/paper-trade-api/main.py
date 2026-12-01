"""Entry point — `python main.py` or `uvicorn main:app`.

Mirrors the team convention: real factory + lifespan live in `app.main`.
"""

# Load ops/local.env into the environment BEFORE the app (and its config
# modules) import, so switches set there — live-trade gates, secrets — apply
# to the backend, not just to aryad via the supervisor. (2026-07-07)
def _load_local_env() -> None:
    import os
    from pathlib import Path
    # GB_SETTINGS_FILE (2026-12-01): the self-hosted build mounts the user's
    # settings file here (docker-compose); the dev Mac keeps ops/local.env.
    env_file = Path(os.environ.get("GB_SETTINGS_FILE") or
                    Path(__file__).resolve().parents[2] / "ops" / "local.env")
    if not env_file.is_file():
        return
    for raw in env_file.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        # setdefault: an explicit env var (supervisor / launchd) always wins
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_local_env()

from app.main import app  # noqa: E402  (must import AFTER local.env is loaded)

__all__ = ["app"]


if __name__ == "__main__":
    import uvicorn

    from config.config_context import config

    uvicorn.run(
        "app.main:app",
        host=config.server.host,
        port=config.server.port,
        log_config=None,
        access_log=False,
    )
