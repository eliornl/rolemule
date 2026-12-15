"""``rolemule serve`` — run the RoleMule web server from the installed package.

Server imports (``main``, ``uvicorn``) are deferred to call time so the CLI
client stays importable without the server stack loaded.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import typer


def run_server(
    host: Optional[str] = None,
    port: Optional[int] = None,
    data_dir: Optional[Path] = None,
) -> None:
    """Start the web server. Single worker; data defaults to ./data."""
    if data_dir is not None:
        os.environ["ROLEMULE_DATA_DIR"] = str(data_dir)
        # A repo .env DATABASE_URL would otherwise silently pin the DB to
        # ./data, defeating --data-dir. An explicit process-env DATABASE_URL
        # still wins (setdefault); the dotenv file loses to process env.
        db_path = (data_dir.resolve() / "rolemule.db").as_posix()
        os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")

    import main as server_main
    import uvicorn

    try:
        uvicorn.run(
            server_main.app,
            host=host if host is not None else server_main.settings.host,
            port=port if port is not None else server_main.settings.port,
            # Single worker: SQLite + in-process cache/locks (see docs/SELF_HOSTING.md).
            workers=1,
            log_level=server_main.settings.log_level.lower(),
            access_log=False,
            log_config=None,
        )
    except OSError as exc:
        typer.secho(f"Cannot start server: {exc.strerror or exc}", fg="red", err=True)
        raise typer.Exit(code=1) from exc


def serve(
    host: Optional[str] = typer.Option(None, "--host", help="Bind host (default: 127.0.0.1)."),
    port: Optional[int] = typer.Option(None, "--port", min=1, max=65535, help="Bind port (default: 8000)."),
    data_dir: Optional[Path] = typer.Option(
        None,
        "--data-dir",
        help="Data directory for DB/secrets (default: ./data). "
        "An explicit DATABASE_URL process env var overrides the DB path only.",
    ),
) -> None:
    """Start the RoleMule web server (default http://127.0.0.1:8000)."""
    if host is not None and not host.strip():
        raise typer.BadParameter("--host cannot be empty")
    run_server(host=host, port=port, data_dir=data_dir)
