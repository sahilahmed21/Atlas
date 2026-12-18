#!/usr/bin/env python3
"""Small operator entry point for the offline demo and the local gateway."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_IMPORT_DIRS = (
    "platform/gateway",
    "platform/tenant",
    "platform/registry",
    "platform/router",
    "platform/observability",
    "platform/recorder",
    "workers",
    "evals",
    "benchmarks",
)


def _install_import_paths() -> None:
    for rel in _IMPORT_DIRS:
        path = str(ROOT / rel)
        if path not in sys.path:
            sys.path.insert(0, path)


def _cmd_demo(args: argparse.Namespace) -> int:
    _install_import_paths()
    from demo import main

    workdir = Path(args.workdir) if args.workdir else None
    if workdir is not None:
        workdir.mkdir(parents=True, exist_ok=True)
        result = main(workdir)
    else:
        with tempfile.TemporaryDirectory(prefix="atlas-demo-") as tmp:
            result = main(Path(tmp))
    print(json.dumps(result, indent=2, default=list))
    return 0


def _cmd_gateway(args: argparse.Namespace) -> int:
    _install_import_paths()
    import uvicorn

    from app import create_app_from_env

    if args.strategy:
        os.environ["ATLAS_STRATEGY"] = args.strategy
    if args.load_margin is not None:
        os.environ["ATLAS_PREFIX_LOAD_MARGIN"] = str(args.load_margin)
    if args.recorder_db:
        db = Path(args.recorder_db).expanduser()
        db.parent.mkdir(parents=True, exist_ok=True)
        os.environ["ATLAS_RECORDER_DB"] = str(db)
    if args.allow_query_key:
        os.environ["ATLAS_ALLOW_QUERY_KEY"] = "1"

    uvicorn.run(
        create_app_from_env(),
        host=args.host,
        port=args.port,
        log_level=args.log_level,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Atlas demo and gateway launcher")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="record, replay, and gate the offline agent demo")
    demo.add_argument("--workdir", help="keep artifacts in this directory instead of a temp dir")
    demo.set_defaults(func=_cmd_demo)

    gateway = sub.add_parser("gateway", help="run the OpenAI-compatible gateway")
    gateway.add_argument("--host", default="127.0.0.1")
    gateway.add_argument("--port", type=int, default=8080)
    gateway.add_argument(
        "--strategy", choices=("round_robin", "least_load", "prefix_aware")
    )
    gateway.add_argument("--load-margin", type=int, help="prefix gate margin; 0 disables")
    gateway.add_argument("--recorder-db", help="enable the recorder at this SQLite path")
    gateway.add_argument("--allow-query-key", action="store_true")
    gateway.add_argument("--log-level", default="info")
    gateway.set_defaults(func=_cmd_gateway)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
