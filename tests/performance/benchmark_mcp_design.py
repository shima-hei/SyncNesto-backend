"""隔離DBと組み込みMCPで設計読み取りの変更前後を測る手動計測。"""

import ast
import hashlib
import json
import math
import statistics
import subprocess
from pathlib import Path
from time import perf_counter, process_time
from uuid import uuid4

from sqlalchemy import event

from app.core.config import settings
from app.services import mcp_design
from tests.routers.test_mcp import context as context
from tests.routers.test_mcp import remote_context as remote_context

ROOT = Path(__file__).resolve().parents[2]
METHODS = {"read_artifact", "read_items"}


def baseline() -> tuple[str, dict]:
    """PR基点の読み取り関数を同じ環境で比較できるように取り出す。"""
    base = subprocess.check_output(
        ["git", "merge-base", "origin/develop", "HEAD"], cwd=ROOT, text=True
    ).strip()
    source = subprocess.check_output(
        ["git", "show", f"{base}:app/services/mcp_design.py"], cwd=ROOT, text=True
    )
    tree = ast.parse(source)
    functions: list[ast.stmt] = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in METHODS
    ]
    namespace = dict(vars(mcp_design))
    exec(
        compile(ast.Module(body=functions, type_ignores=[]), "<git-baseline>", "exec"),
        namespace,
    )
    return base, {name: namespace[name] for name in METHODS}


def summarize(samples: list[dict]) -> dict:
    """応答サイズとSQLが測定中に変わらないことを検証する。"""
    result = {}
    for field in ("sql", "body_column_selects", "bytes"):
        values = {sample[field] for sample in samples}
        assert len(values) == 1
        result[field] = values.pop()
    for field in ("cpu_ms", "elapsed_ms"):
        values = sorted(sample[field] for sample in samples)
        result[f"{field}_mean"] = round(statistics.mean(values), 3)
        result[f"{field}_p95"] = round(values[math.ceil(len(values) * 0.95) - 1], 3)
    result["samples"] = len(samples)
    return result


def test_compare_mcp_design_reads(client, context, remote_context, db, monkeypatch):
    """同じOAuth接続と設計で、交互に測り全応答の同一性を確かめる。"""
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", True)
    _, project, _ = context
    remote, _ = remote_context
    project_id = project.id
    mockups = [
        {
            "id": str(uuid4()),
            "name": f"Fixture {i}",
            "html": f"<p>{i} " + "x" * 86_000 + "</p>",
        }
        for i in range(5)
    ]
    created = client.post(
        f"/projects/{project_id}/specifications",
        json={
            "title": "Synthetic screen",
            "content": {"type": "screen", "mockups": mockups},
        },
    )
    assert created.status_code == 201, created.text
    design_id = created.json()["id"]
    base, original = baseline()
    result = {
        "base": base,
        "fixture_html_chars": sum(len(item["html"]) for item in mockups),
    }
    bind = db.get_bind()
    for tool, arguments in (
        ("summary", {"name": "get_design_artifact", "arguments": {}}),
        (
            "mockup_page",
            {
                "name": "get_design_items",
                "arguments": {"section": "mockups", "page": 2, "page_size": 1},
            },
        ),
    ):
        arguments["arguments"].update(project_id=project_id, design_id=design_id)
        request = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": arguments,
        }
        samples: dict[str, list[dict]] = {"before": [], "after": []}
        hashes = set()
        for mode in ("before", "after", "after", "before"):
            with monkeypatch.context() as patch:
                if mode == "before":
                    for name, function in original.items():
                        patch.setattr(mcp_design, name, function)
                for index in range(16):
                    queries = []

                    def record(
                        conn, cursor, statement, parameters, context, executemany
                    ):
                        queries.append(statement)

                    event.listen(bind, "before_cursor_execute", record)
                    start_cpu, start_wall = process_time(), perf_counter()
                    try:
                        response = remote.post("/mcp", json=request)
                    finally:
                        cpu_ms = (process_time() - start_cpu) * 1000
                        elapsed_ms = (perf_counter() - start_wall) * 1000
                        event.remove(bind, "before_cursor_execute", record)
                    assert response.status_code == 200, response.text
                    body = response.json()["result"]
                    assert not body.get("isError")
                    structured = body["structuredContent"]
                    assert json.loads(body["content"][0]["text"]) == structured
                    canonical = json.dumps(structured, sort_keys=True).encode()
                    hashes.add(hashlib.sha256(canonical).hexdigest())
                    if index:
                        samples[mode].append(
                            {
                                "cpu_ms": cpu_ms,
                                "elapsed_ms": elapsed_ms,
                                "sql": len(queries),
                                "body_column_selects": sum(
                                    "specifications.content" in query
                                    for query in queries
                                ),
                                "bytes": len(response.content),
                            }
                        )
        assert len(hashes) == 1
        result[tool] = {mode: summarize(values) for mode, values in samples.items()}
        result[tool]["canonical_response_sha256"] = hashes.pop()
    target = ROOT / ".verify" / "mcp-design-measurement.json"
    target.write_text(json.dumps(result, indent=2) + "\n")
