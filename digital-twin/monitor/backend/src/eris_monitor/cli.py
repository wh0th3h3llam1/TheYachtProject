"""Command line: ``eris_monitor serve`` runs the whole system; ``eris_monitor check`` verifies the setup;
``eris_monitor db upgrade`` brings the database schema to the latest migration."""
from __future__ import annotations

import argparse
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eris_monitor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run every service and the console")
    serve.add_argument("--with-twin-api", action="store_true", help="mount the PostgreSQL-backed Eris API under /eris")
    serve.add_argument("--project", action="store_true", help="serve the Eris homepage, Bridge, camera watch and control room together")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    serve.add_argument("--commission-s", type=float, default=1800.0)
    serve.add_argument("--no-models", action="store_true", help="rule detectors only")
    sub.add_parser("check", help="load the configuration, policies and models and report")
    db = sub.add_parser("db", help="database schema")
    db.add_argument("action", choices=["upgrade", "current"],
                    help="upgrade: create or migrate to the latest revision; current: show the applied revision")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from .config import load_settings
    settings = load_settings()
    if args.cmd == "db":
        from .db import Database
        database = Database(settings.database_url)
        try:
            if args.action == "upgrade":
                print(f"database {database.ensure_schema()}: {settings.database_url}")
            from sqlalchemy import inspect, text
            rev = None
            if "alembic_version" in inspect(database.engine).get_table_names():
                with database.engine.connect() as conn:
                    rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            print(f"revision: {rev or 'none (not under migrations yet)'}")
        finally:
            database.dispose()
        return 0
    if args.cmd == "check":
        from .governor import load_policy
        from .perception import load_models
        from .registry import load_vessel
        v = load_vessel(settings.vessel_file)
        print(f"vessel: {v.name}, {len(v.cameras)} cameras, {len(v.sensors)} sensors")
        print(f"governor policy {load_policy(settings.policy_file)['version']}")
        print(f"models: {load_models(settings.models_dir).info()}")
        print(f"cloud model configured: {bool(settings.llm_cloud_api_key)}")
        return 0

    import uvicorn

    from .api import create_app
    from .runtime import Runtime
    platform = None
    if args.with_twin_api:
        if not args.project:
            ap.error("--with-twin-api requires --project")
        try:
            from eris.api import app as platform
        except ModuleNotFoundError as error:
            ap.error(f"Install the sibling digital-twin/backend package for the Eris platform ({error})")

    if args.project:
        twin = settings.root.parent
        if not (twin / "web/dist/index.html").is_file():
            ap.error("build digital-twin/web with npm ci and npm run build first")
        import json
        manifest = json.loads((settings.root / "local-assets.json").read_text(encoding="utf-8"))
        missing = [path for path in manifest if not (settings.root / path).is_file()]
        if missing:
            ap.error(f"Missing {missing[0]}. Run monitor/prepare_assets.py with the local source snapshot first.")
        print(f"Project at http://{args.host or settings.api_host}:{args.port or settings.api_port}/ "
              "with /app/, /twin/ and /control-room/", flush=True)
    rt = Runtime(settings, commission_s=args.commission_s, with_models=not args.no_models).start()
    try:
        app = create_app(rt, project=args.project, platform=platform)
        config = uvicorn.Config(app, host=args.host or settings.api_host,
                                port=args.port or settings.api_port, log_level="warning")
        server = uvicorn.Server(config)
        if platform is not None and sys.platform == "win32":
            # psycopg's async connections require a selector event loop on Windows.
            import asyncio
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(server.serve())
        else:
            server.run()
        if not server.started:
            return 1
    finally:
        rt.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
