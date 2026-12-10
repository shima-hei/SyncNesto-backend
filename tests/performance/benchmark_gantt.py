"""Measure the Gantt read and planning save against disposable PostgreSQL."""

import json
import math
import statistics
import subprocess
from datetime import date
from pathlib import Path
from time import perf_counter

from sqlalchemy import event

from app.models.task import Task, TaskDependency
from tests.helpers.auth import authorize_as


def measure(engine, operation, *, iterations=100, requests_per_sample=1):
    samples, statements = [], []

    def count(*_):
        statements[-1] += 1

    event.listen(engine, "before_cursor_execute", count)
    try:
        for _ in range(iterations + 5):
            statements.append(0)
            started = perf_counter()
            response = operation()
            samples.append((perf_counter() - started) * 1000)
            assert response.status_code == 200, response.text
    finally:
        event.remove(engine, "before_cursor_execute", count)
    warm = sorted(samples[5:])
    return {
        "iterations": len(warm),
        "p50_ms": round(statistics.median(warm), 2),
        "p95_ms": round(warm[math.ceil(0.95 * len(warm)) - 1], 2),
        "sql_p50": statistics.median(statements[5:]),
        "sql_total": sum(statements[5:]),
        "requests_per_sample": requests_per_sample,
        "errors": 0,
    }


def test_gantt_read_and_save(
    client, db, create_test_project, create_test_user, assign_project_role
):
    actor = create_test_user()
    authorize_as(client, actor)
    scenarios = {}
    paths = client.get("/openapi.json").json()["paths"]
    supports_batch = "/projects/{project_id}/gantt/planning-preview" in paths
    for size in (100, 500, 1000):
        project = create_test_project(project_code=f"GB{size}")
        assign_project_role(user=actor, project=project, role_key="manager")
        tasks = [
            Task(
                project_id=project.id,
                task_code=f"PERF-{i + 1}",
                title=f"計測タスク {i + 1}",
                description="要件・設計との照合用の合成データ。" * 24,
                start_date=date(2026, 12, 1),
                due_date=date(2026, 12, 12),
            )
            for i in range(size)
        ]
        db.add_all(tasks)
        db.flush()
        for i in range(1, size):
            if i % 5:
                tasks[i].parent_task_id = tasks[i - (i % 5)].id
            if i % 3 == 0:
                db.add(
                    TaskDependency(
                        predecessor_task_id=tasks[i - 1].id,
                        successor_task_id=tasks[i].id,
                        dependency_type="finish_to_start",
                    )
                )
        db.commit()
        route = f"/projects/{project.id}/gantt"
        scenarios[f"read_{size}"] = measure(db.get_bind(), lambda: client.get(route))
        scenarios[f"read_{size}_90days"] = measure(
            db.get_bind(),
            lambda: client.get(
                route, params={"start_date": "2026-11-15", "end_date": "2027-02-12"}
            ),
        )
        if size == 100:
            version = tasks[1].version
            task_route = f"/tasks/{tasks[1].id}/planning"

            def save():
                nonlocal version
                result = client.patch(
                    task_route,
                    json={
                        "version": version,
                        "start_date": "2026-12-0" + str(version % 2 + 1),
                    },
                )
                if result.is_success:
                    version = result.json()["version"]
                return result

            scenarios["save_start_date"] = measure(db.get_bind(), save)
            initial = tasks[10:40]
            versions = {task.id: task.version for task in initial}
            iteration = 0

            def save_30():
                nonlocal iteration
                iteration += 1
                moved = f"2026-12-0{iteration % 2 + 1}"
                rows = [
                    {"task_id": task_id, "version": task_version, "start_date": moved}
                    for task_id, task_version in versions.items()
                ]
                if supports_batch:
                    preview = client.post(
                        route + "/planning-preview", json={"rows": rows}
                    )
                    assert preview.status_code == 200, preview.text
                    result = client.patch(
                        route + "/planning",
                        json={"rows": rows, "preview": preview.json()},
                    )
                    assert result.status_code == 200, result.text
                    versions.update(
                        (task["id"], task["version"]) for task in result.json()
                    )
                else:
                    for row in rows:
                        task_id = row.pop("task_id")
                        result = client.patch(f"/tasks/{task_id}/planning", json=row)
                        assert result.status_code == 200, result.text
                        versions[task_id] = result.json()["version"]
                return result

            scenarios["save_start_date_30"] = measure(
                db.get_bind(),
                save_30,
                iterations=30,
                requests_per_sample=2 if supports_batch else 30,
            )

    root = Path(".verify")
    root.mkdir(exist_ok=True)
    (root / "gantt-performance.json").write_text(
        json.dumps(
            {
                "sha": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], text=True
                ).strip(),
                "scenarios": scenarios,
            },
            indent=2,
        )
    )
