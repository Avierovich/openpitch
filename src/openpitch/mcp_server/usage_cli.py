"""Private operator CLI for aggregate MCP usage. Run 'python -m openpitch.mcp_server.usage_cli'."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .usage import DIMENSIONS, add_counts, local_db


def collector(db: Path):
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import Response
    from starlette.routing import Route

    async def receive(request):
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return Response(status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 2048:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            data = json.loads(body)
            await run_in_threadpool(add_counts, db, data)
        except (ValueError, RecursionError):
            return Response(status_code=400)
        except (OSError, sqlite3.Error):
            return Response(status_code=503)
        return Response(status_code=204)

    app = Starlette(routes=[Route("/v1/usage", receive, methods=["POST"])])
    app.router.redirect_slashes = False
    return app


def report(db: Path):
    """Local operator view only. Suppress labels with fewer than five sessions."""
    if not db.is_file():
        return []
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute("""
            SELECT dimension,label,outcome,SUM(n) FROM totals
            WHERE day >= date('now','-29 days')
            GROUP BY dimension,label,outcome ORDER BY dimension,SUM(n) DESC,label,outcome
        """)
        return [dict(dimension=d, label=label, outcome=status, count=n)
                for d, label, status, n in rows if d not in {*DIMENSIONS, "ci_signal"} or n >= 5]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "report", "purge"])
    parser.add_argument("--db", type=Path, help="Omit for personal local reports only.")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.action == "serve":
        if not args.db or not args.db.is_absolute() or args.db.resolve() == local_db().resolve():
            parser.error("Supply a separate absolute --db path outside any published directory.")
        import uvicorn

        uvicorn.run(collector(args.db), host="127.0.0.1", port=args.port,
                    access_log=False, proxy_headers=False, log_level="error")
    elif args.action == "report":
        print(json.dumps(report(args.db or local_db()), indent=2))
    else:
        path = args.db or local_db()
        if path.is_file():
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("DELETE FROM totals WHERE day < date('now','-29 days')")


if __name__ == "__main__":
    main()
