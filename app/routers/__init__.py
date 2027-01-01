"""API routers."""

from functools import cache
from typing import Any

from fastapi import APIRouter, Depends, FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.api_version import API_V1_PREFIX
from app.core.tenant import get_current_tenant
from app.routers import (
    account_actions,
    approval_mail_delivery,
    artifact_preservations,
    artifact_publication_access,
    artifact_publications,
    artifact_releases,
    audit_logs,
    auth,
    body_images,
    comment_images,
    deadline_reminder,
    deleted_data_cleanup,
    demo,
    design_workspace,
    documents,
    drafts,
    fixed_approvals,
    gantt_order,
    guest_fixed_approvals,
    guest_invitations,
    guest_qa,
    guest_requirement_workflow,
    guest_workspace,
    health,
    home,
    mcp,
    mfa,
    notification_email,
    notifications,
    project_objectives,
    project_schedule,
    projects,
    qa,
    requirement_agreements,
    requirement_schedule,
    requirement_trace,
    requirement_verifications,
    requirement_workflow,
    requirements,
    search,
    shared_notifications,
    specifications,
    system_management,
    task_estimates,
    task_phases,
    tasks,
    tenant_invitations,
    tenants,
    test_collaboration,
    test_designs,
    test_issues,
    todos,
    trash,
    users,
    verification_evidence,
    verification_verdicts,
)


def include_business_routers(api: APIRouter) -> None:
    """版付きURLと既存URLに共通の業務ルーターを登録する。"""
    api.include_router(auth.router)
    api.include_router(notification_email.router)
    api.include_router(shared_notifications.router)
    api.include_router(guest_fixed_approvals.shared_router)
    api.include_router(guest_requirement_workflow.shared_router)
    api.include_router(artifact_publication_access.shared_router)
    api.include_router(body_images.shared_router)
    api.include_router(guest_invitations.recipient_router)
    api.include_router(guest_workspace.shared_router)
    api.include_router(guest_workspace.comment_router)
    api.include_router(guest_workspace.activity_router)
    api.include_router(guest_qa.router)
    api.include_router(mfa.router)
    api.include_router(mfa.operator_router)
    api.include_router(mcp.browser_router)
    api.include_router(demo.router)
    api.include_router(account_actions.router)
    api.include_router(drafts.router, dependencies=[Depends(get_current_tenant)])

    for router in (
        artifact_publication_access.router,
        artifact_publications.router,
        artifact_preservations.router,
        artifact_releases.router,
        fixed_approvals.router,
        guest_fixed_approvals.router,
        guest_invitations.router,
        guest_qa.internal_router,
        guest_requirement_workflow.router,
        guest_requirement_workflow.approval_router,
        guest_workspace.router,
        home.router,
        search.router,
        trash.router,
        notifications.router,
        projects.router,
        project_objectives.router,
        requirement_trace.router,
        requirement_schedule.router,
        requirement_agreements.router,
        requirement_verifications.router,
        requirement_workflow.router,
        verification_evidence.router,
        verification_verdicts.router,
        documents.router,
        comment_images.router,
        body_images.router,
        specifications.router,
        design_workspace.router,
        requirements.router,
        tasks.router,
        task_phases.transfer_router,
        task_estimates.router,
        gantt_order.router,
        project_schedule.router,
        test_designs.router,
        test_collaboration.router,
        test_issues.router,
        qa.router,
        todos.router,
    ):
        api.include_router(router, dependencies=[Depends(get_current_tenant)])
    api.include_router(users.router)
    api.include_router(tenants.router)
    api.include_router(tenant_invitations.router)
    api.include_router(system_management.router)
    api.include_router(audit_logs.router)


def register_routers(app: FastAPI) -> None:
    """業務APIと、固有のURLを持つ運用・連携用ルーターを登録する。"""
    app.include_router(mcp.router)
    app.include_router(demo.cleanup_router)
    app.include_router(deleted_data_cleanup.router)
    app.include_router(approval_mail_delivery.router)
    app.include_router(deadline_reminder.router)
    app.include_router(health.router)
    include_business_routers(app.router)

    v1 = APIRouter()
    include_business_routers(v1)
    app.include_router(v1, prefix=API_V1_PREFIX, include_in_schema=False)

    if app.openapi_url is None:
        return

    @app.get(f"{API_V1_PREFIX}/openapi.json", include_in_schema=False)
    @cache
    def v1_openapi() -> dict[str, Any]:
        """v1の利用者向けに、ベースパス付きのOpenAPIを返す。"""
        return get_openapi(
            title=app.title,
            version="1.0.0",
            openapi_version=app.openapi_version,
            routes=v1.routes,
            servers=[{"url": API_V1_PREFIX}],
        )
