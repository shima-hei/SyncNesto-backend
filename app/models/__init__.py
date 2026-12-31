"""SQLAlchemy models."""

from app.models.account_action import AccountAction
from app.models.artifact_preservation import (
    ArtifactPreservation,
    ArtifactPreservationObject,
)
from app.models.artifact_publication import ArtifactPublication, ArtifactPublicationNode
from app.models.artifact_publication_access import (
    ArtifactPublicationEvent,
    ArtifactPublicationGrant,
    GuestProjectProfile,
    ProjectGuestParticipation,
    SharedCommentFile,
    SharedCommentMention,
    SharedPublicationComment,
)
from app.models.artifact_release import ArtifactRelease, ArtifactReleaseNode
from app.models.audit_log import AuditLog
from app.models.comment_image import CommentImage
from app.models.comment_mention import CommentMention
from app.models.demo import DemoOwnedUser, DemoSession, DemoStartBudget, DemoUpload
from app.models.design_review_request import (
    DesignReviewRequest,
    DesignReviewRequestTarget,
)
from app.models.design_workspace import (
    DesignCollection,
    DesignImpactDecision,
    DesignMembership,
    DesignPlacement,
    ScreenListEditReceipt,
    WireframePartRevision,
)
from app.models.document import (
    DocumentAttachment,
    DocumentLink,
    DocumentRevision,
    ProjectDocument,
)
from app.models.draft import Draft
from app.models.fixed_approval import (
    FixedApprovalEvent,
    FixedApprovalRequest,
    FixedApprovalRequirementBasis,
    LegacyApprovalImport,
)
from app.models.guest_fixed_approval import FixedApprovalGuestBinding
from app.models.guest_invitation import (
    ProjectGuestInvitation,
    ProjectGuestInvitationCheck,
    ProjectGuestInvitationEvent,
)
from app.models.login_attempt import LoginAttempt
from app.models.mcp import (
    McpAuthorizationRequest,
    McpConnection,
    McpCredential,
    McpOperationReceipt,
)
from app.models.mfa import MfaFactor, MfaFlow, MfaRecoveryCode, MfaRecoveryRequest
from app.models.notification import Notification
from app.models.notification_email import (
    NotificationEmailAttempt,
    NotificationEmailDelivery,
    NotificationEmailPreference,
)
from app.models.project import Project, ProjectMember
from app.models.project_goal_source_event import ProjectGoalSourceEvent
from app.models.project_schedule import (
    ProjectCalendarEvent,
    ProjectScheduleAssumption,
    ProjectScheduleAssumptionTask,
)
from app.models.qa import QaCategory, QaChangeLog, QaComment, QaItem, QaItemLink
from app.models.rbac import Permission, Role, RolePermission, UserRole
from app.models.request_limit import RequestLimit
from app.models.requirement import (
    Requirement,
    RequirementApproval,
    RequirementChangeLog,
    RequirementComment,
    RequirementDetail,
    RequirementDocument,
    RequirementLink,
    RequirementRelation,
    RequirementReview,
    RequirementRevision,
    RequirementSection,
    RequirementTargetComment,
)
from app.models.requirement_document_creation import RequirementDocumentCreationReceipt
from app.models.requirement_verification import (
    RequirementVerificationPlan,
    RequirementVerificationRevision,
)
from app.models.requirement_workflow import (
    RequirementReviewConfirmation,
    RequirementReviewThread,
    RequirementReviewThreadEvent,
    RequirementWorkflowGuestBinding,
    RequirementWorkflowParticipant,
    RequirementWorkflowRequest,
)
from app.models.review_account import ReviewAccountGrant
from app.models.session import UserSession
from app.models.specification import (
    Specification,
    SpecificationComment,
    SpecificationLink,
    SpecificationRevision,
)
from app.models.task import (
    Board,
    BoardColumn,
    Milestone,
    RequirementTaskRelation,
    Task,
    TaskChangeLog,
    TaskComment,
    TaskDependency,
)
from app.models.task_estimate import TaskEstimateBaseline, TaskEstimateRevision
from app.models.task_phase import ProjectPhase, ProjectPhaseEvent
from app.models.task_type import ProjectTaskType
from app.models.tenant import Tenant, TenantMember
from app.models.tenant_invitation import TenantInvitation
from app.models.test_design import (
    ExpectedValue,
    Factor,
    FactorLevel,
    PatternTable,
    RequirementTestItem,
    TestCase,
    TestCaseIssue,
    TestDesign,
    TestDesignColumn,
    TestDesignComment,
    TestDesignCommentChange,
    TestDesignLayout,
    TestEvidence,
    TestExecution,
    TestItem,
    TestItemPattern,
    TestPattern,
    TestPatternExpectedValue,
    TestPatternValue,
)
from app.models.todo import Todo, TodoLink
from app.models.user import User
from app.models.verification_evidence import (
    VerificationEvidenceObject,
    VerificationEvidenceSet,
)
from app.models.verification_verdict import VerificationEvent, VerificationRequest

__all__ = [
    "ProjectCalendarEvent",
    "ProjectScheduleAssumption",
    "ProjectScheduleAssumptionTask",
    "ProjectTaskType",
    "VerificationEvent",
    "VerificationRequest",
    "VerificationEvidenceObject",
    "VerificationEvidenceSet",
    "RequirementVerificationPlan",
    "RequirementVerificationRevision",
    "FixedApprovalGuestBinding",
    "ProjectGuestInvitation",
    "ProjectGuestInvitationCheck",
    "ProjectGuestInvitationEvent",
    "ArtifactPublicationEvent",
    "ArtifactPublicationGrant",
    "GuestProjectProfile",
    "ProjectGuestParticipation",
    "SharedCommentFile",
    "SharedCommentMention",
    "SharedPublicationComment",
    "ArtifactPublication",
    "ArtifactPublicationNode",
    "FixedApprovalEvent",
    "FixedApprovalRequest",
    "FixedApprovalRequirementBasis",
    "LegacyApprovalImport",
    "ArtifactPreservation",
    "ArtifactPreservationObject",
    "ArtifactRelease",
    "ArtifactReleaseNode",
    "Specification",
    "SpecificationComment",
    "SpecificationLink",
    "SpecificationRevision",
    "ReviewAccountGrant",
    "MfaFactor",
    "MfaFlow",
    "MfaRecoveryCode",
    "MfaRecoveryRequest",
    "McpAuthorizationRequest",
    "McpConnection",
    "McpCredential",
    "McpOperationReceipt",
    "ProjectDocument",
    "DocumentRevision",
    "DocumentAttachment",
    "DocumentLink",
    "DemoOwnedUser",
    "DemoSession",
    "DemoStartBudget",
    "DemoUpload",
    "AccountAction",
    "Tenant",
    "TenantInvitation",
    "TenantMember",
    "RequestLimit",
    "CommentImage",
    "CommentMention",
    "Factor",
    "FactorLevel",
    "PatternTable",
    "RequirementTestItem",
    "TestCase",
    "TestCaseIssue",
    "TestDesign",
    "TestDesignComment",
    "TestDesignCommentChange",
    "TestDesignColumn",
    "TestDesignLayout",
    "TestEvidence",
    "TestExecution",
    "TestItem",
    "TestItemPattern",
    "TestPattern",
    "TestPatternValue",
    "ExpectedValue",
    "TestPatternExpectedValue",
    "AuditLog",
    "Board",
    "BoardColumn",
    "DesignCollection",
    "DesignImpactDecision",
    "DesignReviewRequest",
    "DesignReviewRequestTarget",
    "WireframePartRevision",
    "DesignMembership",
    "DesignPlacement",
    "ScreenListEditReceipt",
    "Draft",
    "LoginAttempt",
    "Notification",
    "NotificationEmailAttempt",
    "NotificationEmailDelivery",
    "NotificationEmailPreference",
    "Milestone",
    "Permission",
    "Project",
    "ProjectPhase",
    "ProjectPhaseEvent",
    "TaskEstimateRevision",
    "TaskEstimateBaseline",
    "ProjectMember",
    "ProjectGoalSourceEvent",
    "Requirement",
    "RequirementApproval",
    "RequirementChangeLog",
    "RequirementComment",
    "RequirementDetail",
    "RequirementDocument",
    "RequirementDocumentCreationReceipt",
    "RequirementWorkflowParticipant",
    "RequirementWorkflowGuestBinding",
    "RequirementWorkflowRequest",
    "RequirementReviewConfirmation",
    "RequirementReviewThread",
    "RequirementReviewThreadEvent",
    "RequirementLink",
    "RequirementRelation",
    "RequirementReview",
    "RequirementRevision",
    "RequirementSection",
    "RequirementTargetComment",
    "RequirementTaskRelation",
    "Role",
    "RolePermission",
    "Task",
    "TaskChangeLog",
    "TaskComment",
    "QaCategory",
    "QaChangeLog",
    "QaComment",
    "QaItem",
    "QaItemLink",
    "Todo",
    "TodoLink",
    "TaskDependency",
    "User",
    "UserRole",
    "UserSession",
]
