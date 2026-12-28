"""Sample public MCP requests against the isolated verify.py PostgreSQL fixture."""

import json
import resource
import statistics
import subprocess
import sys
from datetime import date
from importlib.metadata import version
from pathlib import Path
from time import perf_counter, process_time
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.core.config import settings
from app.core.mcp import PLUGIN_CLIENT_ID
from app.models.design_workspace import DesignCollection, DesignMembership
from app.models.document import ProjectDocument
from app.models.requirement import Requirement, RequirementDocument
from app.models.specification import (
    Specification,
    SpecificationLink,
    SpecificationRevision,
)
from app.models.task import RequirementTaskRelation, Task, TaskDependency
from app.models.test_design import TestDesign, TestItem
from tests.helpers.auth import authorize_as
from tests.routers.test_mcp import connect
from tests.routers.test_mcp import context as context


def encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def test_public_mcp_v014(context, db, monkeypatch):
    from app.main import create_app

    user, project, _ = context
    project_id, user_id = project.id, user.id
    for flag in (
        "mcp_plugin_extended_tools_enabled",
        "mcp_plugin_design_read_tools_enabled",
        "mcp_read_context_enabled",
        "mcp_task_comments_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    callback = "https://chatgpt.com/connector_platform_oauth_redirect"
    monkeypatch.setattr(settings, "mcp_plugin_redirect_uris", [callback])
    monkeypatch.setattr(settings, "mcp_issuer_url", "https://api.example")
    monkeypatch.setattr(settings, "mcp_resource_url", "https://api.example/mcp")

    def specification(kind, title, content):
        return Specification(
            project_id=project_id,
            kind=kind,
            title=title,
            content=content,
            created_by=user_id,
            updated_by=user_id,
        )

    screens = [
        specification(
            "screen",
            f"Fixture screen {index}",
            {
                "type": "screen",
                "mockups": [
                    {
                        "id": str(uuid4()),
                        "name": "Preview",
                        "html": "<p>fixture</p>" * 200,
                        "css": "",
                    }
                ],
            },
        )
        for index in range(80)
    ]
    apis = [
        specification(
            "api",
            f"Fixture API {index}",
            {
                "type": "api",
                "method": "GET",
                "path": f"/fixture/{index}",
                "operation": {"operationId": f"fixture{index}"},
            },
        )
        for index in range(500)
    ]
    databases = [
        specification("database", f"Fixture DB {index}", {"type": "database"})
        for index in range(130)
    ]
    tasks = [
        Task(
            project_id=project_id,
            task_code=f"PERF-{index}",
            title=f"Fixture task {index}",
            description="Search body marker",
        )
        for index in range(150)
    ]
    test_designs = [
        TestDesign(
            project_id=project_id,
            name=f"Fixture {index}",
            created_by=user_id,
            updated_by=user_id,
            description="Test fixture",
        )
        for index in range(80)
    ]
    doc = ProjectDocument(
        project_id=project_id,
        title="Fixture page",
        body="# 見出し😀\n" * 5000,
        created_by=user_id,
        updated_by=user_id,
    )
    requirements = RequirementDocument(
        project_id=project_id, document_code="RD-PERF", title="Fixture requirements"
    )
    db.add_all([*screens, *apis, *databases, *tasks, *test_designs, doc, requirements])
    db.flush()
    requirement = Requirement(
        document_id=requirements.id,
        requirement_code="REQ-PERF",
        title="Synthetic requirement",
        requirement_type="functional",
        description="Fixture requirement body " * 400,
    )
    db.add(requirement)
    group = DesignCollection(
        id=uuid4(),
        project_id=project_id,
        kind="group",
        name="Fixture group",
        configuration={},
    )
    db.add(group)
    db.flush()
    db.add(
        DesignMembership(
            project_id=project_id, group_id=group.id, specification_id=apis[0].id
        )
    )
    db.add(
        SpecificationRevision(
            specification_id=screens[0].id,
            number=1,
            snapshot={"content": screens[0].content},
            created_by=user_id,
        )
    )
    db.add(
        TaskDependency(predecessor_task_id=tasks[0].id, successor_task_id=tasks[1].id)
    )
    for task in tasks[:5]:
        db.add(
            RequirementTaskRelation(
                requirement_id=requirement.id, task_id=task.id, created_by=user_id
            )
        )
    db.add_all(
        [
            TestItem(
                design_id=design.id,
                code=f"TI-{index}",
                position=index,
                content="試験データ😀" * 400,
            )
            for design, count in zip(test_designs[:2], (30, 1000))
            for index in range(count)
        ]
    )
    db.add_all(
        [
            SpecificationLink(specification_id=screens[0].id, task_id=task.id)
            for task in tasks
        ]
    )
    db.commit()

    results = {}
    errors = {}
    bind = db.get_bind()
    stats = []

    def before(*_):
        stats.append(perf_counter())

    def after(*_):
        stats[-1] = (perf_counter() - stats[-1]) * 1000

    with TestClient(create_app(), base_url="https://api.example") as remote:
        authorize_as(remote, user, domain="api.example")
        _, tokens, _ = connect(
            remote, project_id, client_id=PLUGIN_CLIENT_ID, redirect_uri=callback
        )
        remote.cookies.clear()
        remote.headers.update(
            {
                "Authorization": "Bearer " + tokens["access_token"],
                "Accept": "application/json, text/event-stream",
            }
        )

        def request(method, params=None):
            response = remote.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": method,
                    **({"params": params} if params else {}),
                },
            )
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            body = result.get("structuredContent")
            content = result.get("content")
            if body is not None:
                assert json.loads(content[0]["text"]) == body
            return result, {
                "wire_bytes": len(response.content),
                "structured_bytes": encoded_size(body) if body is not None else 0,
                "content_bytes": encoded_size(content) if content is not None else 0,
                "tools_bytes": encoded_size(result["tools"])
                if "tools" in result
                else 0,
                "rows": len(body.get("items", [])) if body is not None else 0,
                "calls": 1,
            }

        def initialize():
            return request(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "mcp-v014-fixture", "version": "1"},
                },
            )

        def call(name, *, error=False, **arguments):
            result, size = request(
                "tools/call",
                {
                    "name": name,
                    "arguments": {
                        "project_id": project_id,
                        **arguments,
                    },
                },
            )
            assert bool(result.get("isError")) is error, (name, result)
            return result, size

        def action(name, **fields):
            return lambda: call(name, **fields)

        def combined(*calls):
            parts = [run()[1] for run in calls]
            return {}, {key: sum(row[key] for row in parts) for key in parts[0]}

        def replay():
            key = uuid4().hex
            create = action(
                "create_task", idempotency_key=key, data={"title": "Fixture write"}
            )
            conflict = action(
                "create_task",
                idempotency_key=key,
                error=True,
                data={"title": "Other fixture write"},
            )
            first, initial_size = create()
            again, repeat_size = create()
            assert first["structuredContent"] == again["structuredContent"]
            _, conflict_size = conflict()
            return {}, {
                key: initial_size[key] + repeat_size[key] + conflict_size[key]
                for key in initial_size
            }

        schedule_version = 1

        def preview_apply():
            nonlocal schedule_version
            key = uuid4().hex
            due_date = "2026-12-08" if schedule_version % 2 else "2026-12-09"
            preview, preview_size = call(
                "preview_task_schedule",
                idempotency_key=key,
                assumptions=["Isolated fixture"],
                changes=[
                    {
                        "task_id": tasks[-1].id,
                        "version": schedule_version,
                        "start_date": "2026-12-07",
                        "due_date": due_date,
                    }
                ],
            )
            applied, applied_size = call(
                "apply_task_schedule",
                idempotency_key=uuid4().hex,
                preview_key=key,
                confirmation_hash=preview["structuredContent"]["confirmation_hash"],
            )
            saved = applied["structuredContent"]["items"][0]
            assert saved["due_date"] == due_date
            schedule_version = saved["version"]
            return {}, {
                field: preview_size[field] + applied_size[field]
                for field in preview_size
            }

        actions = {
            ("PERF-01", "initialize"): initialize,
            ("PERF-01", "tools/list"): lambda: request("tools/list"),
            **{
                ("PERF-02", f"list_design_artifacts {kind} size={size}"): action(
                    "list_design_artifacts", kind=kind, page_size=size
                )
                for kind in ("screen", "api", "database")
                for size in (1, 10, 30)
            },
            ("PERF-02", "no artifacts"): action(
                "list_design_artifacts", q="__no_hit__"
            ),
            ("PERF-02", "list_design_artifacts API max 100"): action(
                "list_design_artifacts", kind="api", page_size=100
            ),
            ("PERF-03", "API name and maturity"): action(
                "search_design_apis", q="Fixture API 1", maturity="contract"
            ),
            ("PERF-03", "API ids"): action("search_design_apis", api_ids=[apis[0].id]),
            ("PERF-03", "API group ordering"): action(
                "search_design_apis", group_id=str(group.id)
            ),
            ("PERF-03", "API no match and group ordering"): action(
                "search_design_apis", q="no-match", group_id=str(uuid4())
            ),
            **{
                ("PERF-04", f"project search {label}"): action(
                    "search_project_items", query=query, entity_types=kinds
                )
                for label, query, kinds in (
                    ("title", "Fixture task 1", None),
                    ("code", "PERF-1", ["task"]),
                    ("body", "Search body marker", ["task"]),
                    ("no hit", "absent-marker", None),
                )
            },
            ("PERF-05", "design summary"): action(
                "get_design_artifact", design_id=screens[0].id
            ),
            ("PERF-05", "design mockups"): action(
                "get_design_items", design_id=screens[0].id, section="mockups"
            ),
            ("PERF-05", "design mockups fixed revision"): action(
                "get_design_items",
                design_id=screens[0].id,
                section="mockups",
                revision=1,
            ),
            ("PERF-05", "design links 150"): action(
                "get_design_links", design_id=screens[0].id
            ),
            ("PERF-05", "design links empty"): action(
                "get_design_links", design_id=screens[1].id
            ),
            ("PERF-06", "requirement summary no relations"): action(
                "get_requirement_context",
                requirement_id=requirement.id,
                detail_level="summary",
                include=[],
            ),
            ("PERF-06", "requirement full all relations"): action(
                "get_requirement_context",
                requirement_id=requirement.id,
                detail_level="full",
            ),
            ("PERF-06", "project brief all"): action(
                "get_project_brief", as_of_date=date(2026, 12, 7).isoformat()
            ),
            ("PERF-06", "project brief base"): action("get_project_brief", include=[]),
            ("PERF-07", "tasks page"): action("list_tasks", page_size=20),
            ("PERF-07", "tasks search page 2"): action(
                "list_tasks", page=2, page_size=10, q="Fixture task"
            ),
            ("PERF-07", "assignee context"): action("get_project_context"),
            ("PERF-07", "task detail"): action("get_task", task_id=tasks[0].id),
            ("PERF-07", "task dependencies"): action(
                "list_task_dependencies", task_id=tasks[0].id
            ),
            ("PERF-07", "milestones"): action("list_milestones"),
            ("PERF-08", "document outline many headings"): action(
                "get_project_document_content", document_id=doc.id
            ),
            ("PERF-08", "document range 8000"): action(
                "get_project_document_content",
                document_id=doc.id,
                version=1,
                mode="text",
                length=8000,
            ),
            ("PERF-08", "test designs 80 page 10"): action(
                "list_test_designs", page_size=10
            ),
            ("PERF-08", "test items 30 page 10"): action(
                "get_test_design", design_id=test_designs[0].id, page_size=10
            ),
            ("PERF-08", "test items 1000 page 10"): action(
                "get_test_design", design_id=test_designs[1].id, page_size=10
            ),
            ("PERF-08", "test items 1000 page 2"): action(
                "get_test_design", design_id=test_designs[1].id, page=2, page_size=10
            ),
            ("PERF-08", "test levels empty items 1000"): action(
                "get_test_design", design_id=test_designs[1].id, component="levels"
            ),
            ("PERF-09", "task create replay and payload conflict"): replay,
            ("PERF-09", "schedule preview and confirmed apply"): preview_apply,
            (
                "PERF-11",
                "screen review, requirement context, task, schedule reads",
            ): lambda: combined(
                action("get_design_artifact", design_id=screens[0].id),
                action("get_design_items", design_id=screens[0].id, section="mockups"),
                action("get_requirement_context", requirement_id=requirement.id),
                action("search_project_items", query="PERF-1", entity_types=["task"]),
                action("get_task", task_id=tasks[1].id),
                action("list_task_dependencies", task_id=tasks[1].id),
            ),
        }
        event.listen(bind, "before_cursor_execute", before)
        event.listen(bind, "after_cursor_execute", after)
        try:
            for (case, label), run in actions.items():
                for phase, trials in (("first", 1), ("warm", 10)):
                    if phase == "first" and case != "PERF-01":
                        continue
                    samples = []
                    for _ in range(trials):
                        stats.clear()
                        wall, cpu = perf_counter(), process_time()
                        result, measure = run()
                        samples.append(
                            {
                                **measure,
                                "cpu_ms": (process_time() - cpu) * 1000,
                                "wall_ms": (perf_counter() - wall) * 1000,
                                "sql": len(stats),
                                "sql_ms": sum(stats),
                            }
                        )
                        if label == "initialize":
                            protocol = result["protocolVersion"]
                            remote.headers["MCP-Protocol-Version"] = result[
                                "protocolVersion"
                            ]
                    median = {
                        key: round(statistics.median(row[key] for row in samples), 3)
                        for key in samples[0]
                    }
                    median["wall_min_ms"] = round(
                        min(row["wall_ms"] for row in samples), 3
                    )
                    median["wall_p95_ms"] = round(
                        max(row["wall_ms"] for row in samples), 3
                    )
                    results[f"{case} / {label} / {phase}"] = {
                        "case": case,
                        "label": label,
                        "phase": phase,
                        "trials": trials,
                        **median,
                    }
                    if label == "tools/list":
                        catalog = result["tools"]
                        assert len(catalog) == 49
            for label, (name, fields) in {
                "invalid": ("search_project_items", {"query": ""}),
                "outside_project": (
                    "get_design_artifact",
                    {"project_id": project_id + 999, "design_id": screens[0].id},
                ),
                "missing": ("get_task", {"task_id": tasks[-1].id + 999}),
            }.items():
                errors[label] = call(name, error=True, **fields)[0]
        finally:
            event.remove(bind, "before_cursor_execute", before)
            event.remove(bind, "after_cursor_execute", after)

    Path(".verify/mcp-v014-benchmark.json").write_text(
        json.dumps(
            {
                "sha": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], text=True
                ).strip(),
                "sdk": version("mcp"),
                "protocol": protocol,
                "process_peak_rss_bytes": resource.getrusage(
                    resource.RUSAGE_SELF
                ).ru_maxrss
                * (1 if sys.platform == "darwin" else 1024),
                "catalog": catalog,
                "errors": errors,
                "cases": results,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
