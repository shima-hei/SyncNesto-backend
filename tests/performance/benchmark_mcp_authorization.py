"""組み込みMCPのOAuth資格情報確認を隔離DBで計測する。"""

import json
from math import ceil
from pathlib import Path
from statistics import mean, median
from time import perf_counter, process_time

from sqlalchemy import event

from app.services import mcp_auth
from tests.performance.benchmark_api import baseline_class
from tests.routers.test_mcp import context as context
from tests.routers.test_mcp import remote_context as remote_context

BASE = "8a172a6ee1eeb176ce597a0074e9b22a135f992b"


def summarize(rows):
    """応答とSQLの前後を比較できるように同じ集計を使う。"""
    result = {"samples": len(rows)}
    for field in ("sql", "bytes"):
        counts = {row[field] for row in rows}
        assert len(counts) == 1
        result[field] = counts.pop()
    for field in ("cpu_ms", "elapsed_ms"):
        values = sorted(row[field] for row in rows)
        result[f"{field}_mean"] = round(mean(values), 3)
        result[f"{field}_median"] = round(median(values), 3)
        result[f"{field}_p95"] = round(values[ceil(len(values) * 0.95) - 1], 3)
    return result


def test_compare_mcp_authorization(remote_context, db, monkeypatch):
    """同じOAuth接続で初期化・一覧・読み取りを交互に実行する。"""
    remote, _ = remote_context
    original = baseline_class(BASE, mcp_auth, "McpAuthService").valid_connection
    bind = db.get_bind()
    overview = {"base": BASE, "scenarios": {}}
    for method, params in (
        (
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "authorization-measurement", "version": "1"},
            },
        ),
        ("tools/list", {}),
        ("tools/call", {"name": "list_projects", "arguments": {}}),
    ):
        request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        for implementation in (original, mcp_auth.McpAuthService.valid_connection):
            with monkeypatch.context() as patch:
                patch.setattr(
                    mcp_auth.McpAuthService, "valid_connection", implementation
                )
                assert remote.post("/mcp", json=request).status_code == 200
        samples = {"before": [], "after": []}
        expected = None
        for order in (("before", "after"), ("after", "before")) * 15:
            for mode in order:
                queries = []

                def count(*_):
                    queries.append(1)

                with monkeypatch.context() as patch:
                    if mode == "before":
                        patch.setattr(
                            mcp_auth.McpAuthService, "valid_connection", original
                        )
                    event.listen(bind, "before_cursor_execute", count)
                    started_cpu, started_elapsed = process_time(), perf_counter()
                    try:
                        response = remote.post("/mcp", json=request)
                    finally:
                        cpu_ms = (process_time() - started_cpu) * 1000
                        elapsed_ms = (perf_counter() - started_elapsed) * 1000
                        event.remove(bind, "before_cursor_execute", count)
                assert response.status_code == 200, response.text
                body = response.json()["result"]
                assert not body.get("isError")
                if expected is None:
                    expected = body
                assert body == expected
                samples[mode].append(
                    {
                        "cpu_ms": cpu_ms,
                        "elapsed_ms": elapsed_ms,
                        "sql": len(queries),
                        "bytes": len(response.content),
                    }
                )
        overview["scenarios"][method] = {
            mode: summarize(rows) for mode, rows in samples.items()
        }
    Path(".verify/mcp-authorization-measurement.json").write_text(
        json.dumps(overview, indent=2) + "\n"
    )
