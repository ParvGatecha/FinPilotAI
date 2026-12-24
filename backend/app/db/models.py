"""Central SQLAlchemy model registry imported by Alembic and app startup."""

from app.core.database import Base
from app.core.idempotency import IdempotencyRecord
from app.modules.accounting.models import (
    EmailMailboxConfig,
    EWayBillRecord,
    IngestionChannelConfig,
    JournalDraftVoucher,
    JournalImportBatch,
    JournalImportRow,
    JournalMappingRule,
    TradeOrderRecord,
    TradeTransaction,
)
from app.modules.approvals.models import ApprovalRequest
from app.modules.audit.models import AuditLog
from app.modules.documents.models import DocumentPage, DocumentRecord
from app.modules.gst.models import (
    GstNoticeRecord,
    GstReconciliationItem,
    GstReconciliationRun,
    GstReturnRecord,
    GstRule,
)
from app.modules.integrations.models import (
    TallyConnection,
    TallyIntegrationLog,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
)
from app.modules.notifications.models import Notification
from app.modules.organizations.models import Company, CompanySetting, Organization
from app.modules.payroll.models import (
    PayrollAttendanceRecord,
    PayrollEmployee,
    PayrollLeaveRequest,
    PayrollPayslip,
    PayrollRun,
    PayrollSalaryRevision,
    PayrollTimeTrackerConfig,
)
from app.modules.reconciliation.models import (
    AccountingReconciliationEntry,
    BankStatementImport,
    BankStatementTransaction,
    ReconciliationMatch,
    ReconciliationMatchBankLink,
    ReconciliationMatchEntryLink,
)
from app.modules.reporting.models import (
    AgingInvoiceRecord,
    AgingPaymentRecord,
    PaymentReminderSchedule,
)
from app.modules.tds.models import (
    TdsInvoiceEntry,
    TdsMonthlySummary,
    TdsPaymentReminder,
    TdsRule,
)
from app.modules.users.models import (
    Invitation,
    OrganizationMember,
    RolePermission,
    UserProfile,
)
from app.modules.work_orders.models import (
    WorkOrderActivity,
    WorkOrderBillingRecord,
    WorkOrderMeasurementSheet,
    WorkOrderProject,
    WorkOrderSitePhoto,
)
from app.modules.workflows.models import (
    ApprovalHistoryEvent,
    WorkflowDefinition,
    WorkflowInstance,
    WorkflowTaskExecution,
)

__all__ = [
    "AccountingReconciliationEntry",
    "AgingInvoiceRecord",
    "AgingPaymentRecord",
    "ApprovalHistoryEvent",
    "ApprovalRequest",
    "AuditLog",
    "BankStatementImport",
    "BankStatementTransaction",
    "Base",
    "Company",
    "CompanySetting",
    "DocumentPage",
    "DocumentRecord",
    "EWayBillRecord",
    "EmailMailboxConfig",
    "GstNoticeRecord",
    "GstReconciliationItem",
    "GstReconciliationRun",
    "GstReturnRecord",
    "GstRule",
    "IdempotencyRecord",
    "IngestionChannelConfig",
    "Invitation",
    "JournalDraftVoucher",
    "JournalImportBatch",
    "JournalImportRow",
    "JournalMappingRule",
    "Notification",
    "Organization",
    "OrganizationMember",
    "PaymentReminderSchedule",
    "PayrollAttendanceRecord",
    "PayrollEmployee",
    "PayrollLeaveRequest",
    "PayrollPayslip",
    "PayrollRun",
    "PayrollSalaryRevision",
    "PayrollTimeTrackerConfig",
    "ReconciliationMatch",
    "ReconciliationMatchBankLink",
    "ReconciliationMatchEntryLink",
    "RolePermission",
    "TallyConnection",
    "TallyIntegrationLog",
    "TallyMasterRecord",
    "TallySyncJob",
    "TallyVoucher",
    "TdsInvoiceEntry",
    "TdsMonthlySummary",
    "TdsPaymentReminder",
    "TdsRule",
    "TradeOrderRecord",
    "TradeTransaction",
    "UserProfile",
    "WorkOrderActivity",
    "WorkOrderBillingRecord",
    "WorkOrderMeasurementSheet",
    "WorkOrderProject",
    "WorkOrderSitePhoto",
    "WorkflowDefinition",
    "WorkflowInstance",
    "WorkflowTaskExecution",
]
