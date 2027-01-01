"""設計ワークスペースの案件内API。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import Field

from app.core.exceptions import ForbiddenError
from app.routers.specifications import Creator, Db, Editor, Reader
from app.schemas.design_content import ArtifactKind, HtmlMockup, ScreenKind
from app.schemas.design_review_request import (
    DesignReviewCreate,
    DesignReviewDecision,
    DesignReviewer,
    DesignReviewRead,
)
from app.schemas.design_workspace import (
    CollectionInput,
    CollectionKind,
    CollectionRead,
    DdlScope,
    DesignDiagram,
    DesignExplorerKind,
    DesignExplorerNode,
    DesignImpactRead,
    DesignImpactUpdate,
    DesignOverview,
    FormatExport,
    GroupRemovalImpact,
    MembershipUpdate,
    MockupPreviewRead,
    OpenApiComponentKind,
    OpenApiImport,
    OpenApiResult,
    OpenApiUsageRead,
    PlacementRead,
    PlacementUpdate,
    ScreenEdgePlacementRead,
    ScreenEdgePlacementUpdate,
)
from app.schemas.screen_design_v3 import (
    ApiCandidates,
    ApiMergeApply,
    ApiMergePlan,
    ApiUses,
    RelatedDraftCreate,
    RelatedDraftRead,
    SharedLayoutUses,
)
from app.schemas.screen_diagram_review import (
    ScreenDiagramCommentCreate,
    ScreenDiagramCommentRead,
    ScreenDiagramReviewRead,
)
from app.schemas.screen_list import (
    ScreenListBatch,
    ScreenListDuplicate,
    ScreenListGroupCreate,
    ScreenListImport,
    ScreenListImportResult,
    ScreenListMember,
    ScreenListQuery,
    ScreenListRead,
    ScreenListRow,
    ScreenListSaved,
)
from app.schemas.specification import (
    ImplementationFilter,
    SpecificationCommentUpdate,
    SpecificationRead,
)
from app.schemas.wireframe_part import (
    WireframePartCreate,
    WireframePartRead,
    WireframePartSummary,
    WireframePartUpdate,
)
from app.services import screen_diagram_review
from app.services.body_image import stored_mockup_preview
from app.services.design_api_merge import apply_merge, preview_merge
from app.services.design_api_usage import usage
from app.services.design_formats import export_ddl, export_openapi, import_specification
from app.services.design_impact import analyze_impact, save_impact
from app.services.design_review_request import DesignReviewService
from app.services.design_workspace import DesignWorkspaceService
from app.services.screen_design_v3 import (
    create_related_draft,
    read_api_uses,
    read_shared_layout_uses,
    search_apis,
)
from app.services.screen_list import ScreenListService
from app.services.wireframe_part import create_part, list_parts, read_part, update_part

router = APIRouter(
    prefix="/projects/{project_id}/design-workspace", tags=["design-workspace"]
)
service = DesignWorkspaceService()
review = DesignReviewService()
screens = ScreenListService()


@router.get("/screen-diagram/comments", response_model=ScreenDiagramReviewRead)
def list_screen_diagram_comments(
    project_id: int,
    db: Db,
    user: Reader,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=100),
):
    return screen_diagram_review.listing(db, project_id, page, page_size)


@router.post(
    "/screen-diagram/comments", status_code=201, response_model=ScreenDiagramCommentRead
)
def post_screen_diagram_comment(
    project_id: int, data: ScreenDiagramCommentCreate, db: Db, user: Editor
):
    return screen_diagram_review.post(db, project_id, data, user)


@router.patch(
    "/screen-diagram/comments/{comment_id}", response_model=ScreenDiagramCommentRead
)
def resolve_screen_diagram_comment(
    project_id: int,
    comment_id: int,
    data: SpecificationCommentUpdate,
    db: Db,
    user: Editor,
):
    return screen_diagram_review.resolve(db, project_id, comment_id, data)


@router.get("/screen-list", response_model=ScreenListRead)
def design_screen_list(
    project_id: int, params: Annotated[ScreenListQuery, Query()], db: Db, user: Reader
):
    """案件の画面を関連、担当、表示条件とともに取得する。"""
    return screens.listing(db, project_id, params, user)


@router.get("/screen-list/rows", response_model=list[ScreenListRow])
def design_screen_rows(
    project_id: int,
    ids: Annotated[
        list[Annotated[int, Field(gt=0, le=2_147_483_647)]],
        Query(min_length=1, max_length=100),
    ],
    db: Db,
    user: Editor,
):
    return screens.listing(
        db, project_id, ScreenListQuery(page_size=100), user, screen_ids=ids
    ).items


@router.post("/screen-list/groups", status_code=201, response_model=CollectionRead)
def create_screen_list_group(
    project_id: int, data: ScreenListGroupCreate, db: Db, user: Editor
):
    return screens.create_group(db, project_id, user, data)


@router.post("/screen-list/import", response_model=ScreenListImportResult)
def import_screen_list(
    project_id: int,
    data: ScreenListImport,
    db: Db,
    user: Creator,
    check_only: bool = False,
):
    if check_only and not screens.specifications.can_read_target(
        db, user, project_id, "specification"
    ):
        raise ForbiddenError()
    return screens.import_screens(db, project_id, user, data, check_only=check_only)


@router.post(
    "/screen-list/{source_id}/duplicate",
    status_code=201,
    response_model=ScreenListSaved,
)
def duplicate_screen_list_row(
    project_id: int, source_id: int, data: ScreenListDuplicate, db: Db, user: Creator
):
    return screens.duplicate(db, project_id, user, source_id, data)


@router.get("/screen-list/members", response_model=list[ScreenListMember])
def design_screen_list_members(project_id: int, db: Db, user: Editor):
    """画面の担当者に指定できる案件内のメンバーを取得する。"""
    return screens.members(db, project_id)


@router.post("/screen-list/edits", response_model=list[ScreenListSaved])
def edit_design_screen_list(
    project_id: int, data: ScreenListBatch, db: Db, user: Editor
):
    """対象版と権限を照合して、新規行と既存行をまとめて保存する。"""
    return screens.save(db, project_id, user, data)


@router.get("/review-requests", response_model=list[DesignReviewRead])
def design_review_requests(
    project_id: int, db: Db, user: Reader, pending_only: bool = True
):
    """自分宛て、または自分が依頼したレビュー・承認を取得する。"""
    return review.listing(db, project_id, user, pending_only)


@router.get("/review-requests/candidates", response_model=list[DesignReviewer])
def design_review_candidates(project_id: int, db: Db, user: Editor):
    """レビューと設計編集権限を持つ案件内の依頼先を返す。"""
    return review.candidates(db, project_id, user)


@router.post("/review-requests", status_code=201, response_model=DesignReviewRead)
def create_design_review_request(
    project_id: int, data: DesignReviewCreate, db: Db, user: Editor
):
    """対象の版を照合して、まとめて1件の依頼にする。"""
    return review.create(db, project_id, user, data)


@router.post("/review-requests/{request_id}/decision", response_model=DesignReviewRead)
def decide_design_review_request(
    project_id: int, request_id: UUID, data: DesignReviewDecision, db: Db, user: Editor
):
    """指定された依頼先が固定した設計を確認・承認する。"""
    return review.decide(db, project_id, request_id, user, data)


@router.get("/overview", response_model=DesignOverview)
def design_overview(project_id: int, db: Db, user: Reader):
    """設計の件数、機能グループと最近の更新を取得する。"""
    can_read_requirements = service.specifications.can_read_target(
        db, user, project_id, "requirement"
    )
    return service.overview(db, project_id, can_read_requirements)


@router.get("/collections", response_model=list[CollectionRead])
def design_collections(
    project_id: int, db: Db, user: Reader, kind: CollectionKind | None = None
):
    """機能グループ・API仕様セット・DBモデルを取得する。"""
    return service.collections(db, project_id, kind)


@router.post("/collections", status_code=201, response_model=CollectionRead)
def create_design_collection(
    project_id: int, data: CollectionInput, db: Db, user: Creator
):
    """機能グループ・API仕様セット・DBモデルを作成する。"""
    return service.save_collection(db, project_id, None, data)


@router.get("/collections/{collection_id}/api-usage", response_model=OpenApiUsageRead)
def design_api_component_usage(
    project_id: int,
    collection_id: UUID,
    db: Db,
    user: Reader,
    category: OpenApiComponentKind,
    name: str = Query(min_length=1, max_length=200),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """共通コンポーネントを参照するAPIと版を返す。"""
    return usage(db, project_id, collection_id, category, name, page, page_size)


@router.patch("/collections/{collection_id}", response_model=CollectionRead)
def update_design_collection(
    project_id: int, collection_id: UUID, data: CollectionInput, db: Db, user: Editor
):
    """既存コレクションを版付きで更新する。"""
    return service.save_collection(db, project_id, collection_id, data)


@router.get("/groups/{group_id}/removal-impact", response_model=GroupRemovalImpact)
def design_group_removal_impact(project_id: int, group_id: UUID, db: Db, user: Editor):
    return service.group_removal_impact(db, project_id, group_id)


@router.delete("/groups/{group_id}", status_code=204)
def remove_design_group(
    project_id: int, group_id: UUID, db: Db, user: Editor, version: int = Query(ge=1)
):
    service.remove_empty_group(db, project_id, group_id, version)


@router.get("/memberships/{specification_id}", response_model=MembershipUpdate)
def read_design_memberships(
    project_id: int, specification_id: int, db: Db, user: Reader
):
    """設計の現在版と同じ案件の所属グループを返す。"""
    return service.memberships(db, project_id, specification_id)


@router.put("/memberships/{specification_id}", response_model=SpecificationRead)
def update_design_memberships(
    project_id: int, specification_id: int, data: MembershipUpdate, db: Db, user: Editor
):
    """設計書の機能グループへの所属を変更する。"""
    return service.save_memberships(db, project_id, specification_id, data, user)


@router.get("/explorer", response_model=list[DesignExplorerNode])
def design_explorer(
    project_id: int,
    kind: DesignExplorerKind,
    db: Db,
    user: Reader,
    group_id: UUID | None = None,
    collection_id: UUID | None = None,
    unclassified: bool = False,
    namespace: str = Query(default="", max_length=63),
):
    """APIとDBの探索に必要な項目を一覧のページサイズと独立して返す。"""
    return service.explorer_nodes(
        db,
        project_id,
        kind,
        group_id=group_id,
        collection_id=collection_id,
        unclassified=unclassified,
        namespace=namespace,
    )


@router.get("/diagram", response_model=DesignDiagram)
def design_diagram(
    project_id: int,
    kind: ArtifactKind,
    db: Db,
    user: Reader,
    group_id: UUID | None = None,
    collection_id: UUID | None = None,
    include_references: bool = False,
    screen_id: int | None = Query(default=None, ge=1),
    screen_kind: ScreenKind | None = None,
    thumbnails: bool = False,
    dictionary_columns: bool = False,
    unclassified: bool = False,
    state: Literal["draft", "in_review", "changes_requested", "approved"] | None = None,
    implementation: ImplementationFilter | None = None,
    namespace: str = Query(default="", max_length=63),
    q: str = Query(default="", max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """図と一覧の共通データを本文なしで取得する。"""
    return service.diagram(
        db,
        project_id,
        kind,
        group_id,
        q,
        page,
        page_size,
        collection_id=collection_id,
        include_references=include_references,
        namespace=namespace,
        state=state,
        implementation=implementation,
        screen_id=screen_id,
        screen_kind=screen_kind,
        thumbnails=thumbnails,
        dictionary_columns=dictionary_columns,
        unclassified=unclassified,
    )


@router.put("/placements", response_model=list[PlacementRead])
def update_design_placements(
    project_id: int, data: PlacementUpdate, db: Db, user: Editor
):
    """配置変更をまとめて保存する。"""
    return service.place(db, project_id, data)


@router.put("/screen-edge-placement", response_model=ScreenEdgePlacementRead)
def update_screen_edge_placement(
    project_id: int, data: ScreenEdgePlacementUpdate, db: Db, user: Editor
):
    """遷移仕様を変更せず、共有図の経路を保存する。"""
    return service.place_screen_edge(db, project_id, data)


@router.get("/api-candidates", response_model=ApiCandidates)
def design_api_candidates(
    project_id: int,
    db: Db,
    user: Reader,
    q: str = Query(default="", max_length=200),
    group_id: UUID | None = None,
    maturity: Literal["all", "provisional", "contract"] = "all",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    api_ids: Annotated[
        list[Annotated[int, Field(ge=1, le=2_147_483_647)]] | None,
        Query(max_length=100),
    ] = None,
):
    return search_apis(db, project_id, q, page, page_size, group_id, maturity, api_ids)


@router.get("/api-uses/{api_id}", response_model=ApiUses)
def design_api_uses(
    project_id: int,
    api_id: int,
    db: Db,
    user: Reader,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    return read_api_uses(db, project_id, api_id, page, page_size)


@router.get("/api-merges/preview", response_model=ApiMergePlan)
def preview_design_api_merge(
    project_id: int, source_id: int, target_id: int, db: Db, user: Editor
):
    return preview_merge(db, project_id, source_id, target_id)


@router.post("/api-merges", response_model=ApiMergePlan)
def apply_design_api_merge(project_id: int, data: ApiMergeApply, db: Db, user: Editor):
    return apply_merge(db, project_id, user, data)


@router.get("/shared-layouts/{layout_id}/uses", response_model=SharedLayoutUses)
def design_shared_layout_uses(
    project_id: int,
    layout_id: int,
    db: Db,
    user: Reader,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    return read_shared_layout_uses(db, project_id, layout_id, page, page_size)


@router.post("/related-drafts", response_model=RelatedDraftRead, status_code=201)
def create_related_design_draft(
    project_id: int, data: RelatedDraftCreate, db: Db, user: Editor, creator: Creator
):
    return create_related_draft(db, project_id, user, data)


@router.post("/mockup-preview", response_model=MockupPreviewRead)
def preview_design_mockup(project_id: int, data: HtmlMockup, db: Db, user: Reader):
    """下書き原本を許可リストで変換し、iframe専用文書を返す。"""
    document, css_blocked = stored_mockup_preview(db, project_id, user.id, data)
    return MockupPreviewRead(document=document, css_blocked=css_blocked)


@router.get("/wireframe-parts", response_model=list[WireframePartSummary])
def design_wireframe_parts(project_id: int, db: Db, user: Reader):
    """案件の共通部品一覧を取得する。"""
    return list_parts(db, project_id)


@router.get("/wireframe-parts/{part_id}", response_model=WireframePartRead)
def read_design_wireframe_part(
    project_id: int,
    part_id: UUID,
    db: Db,
    user: Reader,
    version: int | None = Query(default=None, ge=1, le=2_147_483_647),
):
    """共通部品の最新または指定の固定版を取得する。"""
    return read_part(db, project_id, part_id, version)


@router.post("/wireframe-parts", status_code=201, response_model=WireframePartRead)
def create_design_wireframe_part(
    project_id: int, data: WireframePartCreate, db: Db, user: Creator
):
    """選んだレイアウトを案件共通部品として登録する。"""
    return create_part(db, project_id, data)


@router.patch("/wireframe-parts/{part_id}", response_model=WireframePartRead)
def update_design_wireframe_part(
    project_id: int, part_id: UUID, data: WireframePartUpdate, db: Db, user: Editor
):
    """共通部品の新しい版を作成する。"""
    return update_part(db, project_id, part_id, data)


@router.post("/openapi/import", response_model=OpenApiResult)
def import_design_openapi(project_id: int, data: OpenApiImport, db: Db, user: Editor):
    """仕様セットの差分を取得し、選択した操作だけを取り込む。"""
    if data.selections is not None:
        for permission in ("document:create", "document:update"):
            if not service.specifications.authorization.has_project_permission(
                db, user=user, project_id=project_id, permission_code=permission
            ):
                raise ForbiddenError()
    return import_specification(db, project_id, data, user)


@router.get("/openapi", response_model=FormatExport)
def export_design_openapi(
    project_id: int,
    db: Db,
    user: Reader,
    collection_id: UUID | None = None,
    design_id: int | None = Query(default=None, ge=1),
    revision: int | None = Query(default=None, ge=1),
    scope: Literal["project"] | None = None,
    inspect: bool = False,
):
    """仕様セットの下書き、または指定された固定版のOpenAPIを取得する。"""
    return export_openapi(
        db, project_id, collection_id, design_id, revision, scope=scope, inspect=inspect
    )


@router.get("/ddl", response_model=FormatExport)
def export_design_ddl(
    project_id: int,
    db: Db,
    user: Reader,
    collection_id: UUID | None = None,
    design_id: int | None = Query(default=None, ge=1),
    revision: int | None = Query(default=None, ge=1),
    scope: DdlScope | None = None,
):
    """PostgreSQL向けDDLを生成し、実DBには接続しない。"""
    return export_ddl(db, project_id, collection_id, design_id, revision, scope)


@router.get("/impact/{specification_id}", response_model=DesignImpactRead)
def read_design_impact(
    project_id: int,
    specification_id: int,
    db: Db,
    user: Reader,
    base_version: int | None = Query(default=None, ge=1),
):
    """設計の版を比較し、関連先への確認候補を返す。"""
    row = service.specifications.get(db, project_id, specification_id)
    return analyze_impact(db, project_id, row, user, base_version)


@router.put("/impact/{specification_id}", response_model=DesignImpactRead)
def update_design_impact(
    project_id: int,
    specification_id: int,
    data: DesignImpactUpdate,
    db: Db,
    user: Editor,
):
    """影響の確認状態だけを更新する。"""
    return save_impact(db, project_id, specification_id, data, user)
