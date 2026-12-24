import { clientEnv } from "@/lib/env";

export interface HealthStatus {
  status: string;
  service: string;
  version: string;
  environment: string;
}

export interface AuthUserSummary {
  id: string;
  supabase_user_id: string;
  email: string;
  full_name: string;
  email_verified: boolean;
  is_super_admin: boolean;
}

export interface OrganizationMembershipSummary {
  organization_id: string;
  organization_name: string;
  organization_slug: string;
  role: string;
  base_currency: string;
}

export interface AuthSessionResponse {
  access_token: string;
  refresh_token: string | null;
  token_type: string;
  expires_in: number | null;
  user: AuthUserSummary;
  organizations: OrganizationMembershipSummary[];
}

export interface RegisterResponse {
  user: AuthUserSummary;
  requires_email_verification: boolean;
  access_token: string | null;
  refresh_token: string | null;
  message: string;
}

export interface OrganizationRecord {
  id: string;
  name: string;
  slug: string;
  legal_name: string | null;
  base_currency: string;
  country: string;
  timezone: string;
  fiscal_year_start_month: number;
  is_active: boolean;
  role: string | null;
  created_at: string;
}

export interface CompanySettingRecord {
  id: string;
  organization_id: string;
  company_id: string;
  fiscal_year_start_month: number;
  accounting_method: string;
  invoice_prefix: string;
  next_invoice_number: number;
  gst_enabled: boolean;
  tds_enabled: boolean;
  require_maker_checker: boolean;
  default_payment_terms_days: number;
}

export interface CompanyRecord {
  id: string;
  organization_id: string;
  name: string;
  legal_name: string;
  code: string;
  tax_id: string | null;
  pan: string | null;
  registration_number: string | null;
  base_currency: string;
  country: string;
  address_line1: string | null;
  city: string | null;
  state: string | null;
  postal_code: string | null;
  is_default: boolean;
  is_active: boolean;
  created_at: string;
  settings: CompanySettingRecord | null;
}

export interface MemberRecord {
  member_id: string;
  user_id: string;
  organization_id: string;
  email: string;
  full_name: string;
  job_title: string | null;
  role: string;
  role_label: string;
  is_active: boolean;
  joined_at: string;
}

export interface InvitationRecord {
  id: string;
  organization_id: string;
  email: string;
  role: string;
  status: string;
  expires_at: string;
  accepted_at: string | null;
  created_at: string;
  invite_token?: string | null;
}

export interface PermissionEntry {
  permission: string;
  description: string;
  granted: boolean;
}

export interface RolePermissionMatrixItem {
  role: string;
  role_label: string;
  permissions: PermissionEntry[];
}

export interface UserProfileRecord {
  id: string;
  supabase_user_id: string;
  email: string;
  full_name: string;
  phone: string | null;
  job_title: string | null;
  avatar_url: string | null;
  email_verified: boolean;
  is_super_admin: boolean;
  is_active: boolean;
  last_login_at: string | null;
  created_at: string;
}

export interface DocumentLineItem {
  description: string;
  hsn_sac: string | null;
  quantity: string | null;
  unit_price: string | null;
  taxable_amount: string | null;
  line_total: string | null;
}

export interface ExtractedDocumentData {
  document_number: string | null;
  document_date: string | null;
  supplier: {
    name: string | null;
    gstin: string | null;
    pan: string | null;
    address: string | null;
  };
  customer: {
    name: string | null;
    gstin: string | null;
    pan: string | null;
    address: string | null;
  };
  gstin: string | null;
  pan: string | null;
  billing_address: string | null;
  shipping_address: string | null;
  line_items: DocumentLineItem[];
  taxable_amount: string | null;
  cgst_amount: string | null;
  sgst_amount: string | null;
  igst_amount: string | null;
  total_amount: string | null;
  payment_terms: string | null;
  due_date: string | null;
}

export interface DocumentFieldEvidence {
  value: unknown;
  confidence: number;
  source: string;
  page: number | null;
  snippet: string | null;
  needs_review: boolean;
  reason: string | null;
}

export interface DocumentValidationIssue {
  code: string;
  severity: "error" | "warning";
  field: string | null;
  message: string;
}

export interface DocumentRecord {
  id: string;
  organization_id: string;
  company_id: string | null;
  filename: string;
  content_type: string;
  file_size_bytes: number;
  file_sha256: string;
  document_type: string;
  classification_confidence: number;
  pipeline_stage: string;
  status: string;
  ocr_used: boolean;
  page_count: number;
  image_quality_score: number | null;
  extracted_text: string | null;
  extracted_data: ExtractedDocumentData | null;
  computed_totals: {
    line_taxable_sum: string;
    cgst_amount: string;
    sgst_amount: string;
    igst_amount: string;
    total_tax_amount: string;
    computed_total: string;
    extracted_total: string | null;
    arithmetic_discrepancy: string;
    has_discrepancy: boolean;
  } | null;
  field_evidence: Record<string, DocumentFieldEvidence> | null;
  validation_errors: DocumentValidationIssue[];
  overall_confidence: number;
  is_duplicate: boolean;
  duplicate_of_document_id: string | null;
  approval_request_id: string | null;
  created_at: string;
  updated_at: string;
}

export async function uploadDocumentFile(
  file: File,
  options: { token: string; organizationId: string },
): Promise<DocumentRecord> {
  const formData = new FormData();
  formData.append("file", file);

  const response = await fetch(`${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/documents/upload`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${options.token}`,
      "X-Organization-ID": options.organizationId,
    },
    body: formData,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Upload failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as DocumentRecord;
}

export async function fetchDocumentBlobUrl(
  documentId: string,
  options: { token: string; organizationId: string },
): Promise<string> {
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/documents/${documentId}/file`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError("Failed to load document preview.", response.status);
  }
  const blob = await response.blob();
  return URL.createObjectURL(blob);
}

export interface DocumentDeleteResponse {
  deleted: boolean;
  document_id: string;
  filename: string;
}

export async function deleteDocumentRecord(
  documentId: string,
  options: { token: string; organizationId: string },
): Promise<DocumentDeleteResponse> {
  return apiFetch<DocumentDeleteResponse>(`/api/v1/documents/${documentId}`, {
    method: "DELETE",
    token: options.token,
    organizationId: options.organizationId,
  });
}

export async function routeDocumentToTradeAutomation(
  documentId: string,
  options: { token: string; organizationId: string },
): Promise<TradeTransactionRecord> {
  return apiFetch<TradeTransactionRecord>(
    `/api/v1/accounting/automation/from-document/${documentId}`,
    {
      method: "POST",
      token: options.token,
      organizationId: options.organizationId,
    },
  );
}

export interface MissingLedgerSpec {
  name: string;
  parent_name: string;
  gstin?: string | null;
  tax_duty_head?: string | null;
}

export interface MissingStockItemSpec {
  name: string;
  unit?: string;
  hsn_sac?: string | null;
}

export async function createMissingLedgersInTally(
  transactionId: string,
  options: {
    token: string;
    organizationId: string;
    ledgers?: MissingLedgerSpec[];
    stock_items?: MissingStockItemSpec[];
  },
): Promise<TradeTransactionRecord> {
  return apiFetch<TradeTransactionRecord>(
    `/api/v1/accounting/automation/transactions/${transactionId}/create-missing-ledgers`,
    {
      method: "POST",
      token: options.token,
      organizationId: options.organizationId,
      body: {
        ...(options.ledgers !== undefined ? { ledgers: options.ledgers } : {}),
        ...(options.stock_items !== undefined ? { stock_items: options.stock_items } : {}),
      },
    },
  );
}

export async function retryFailedTallyPost(
  transactionId: string,
  options: { token: string; organizationId: string; voucher_date?: string | null },
): Promise<TradeTransactionRecord> {
  return apiFetch<TradeTransactionRecord>(
    `/api/v1/accounting/automation/transactions/${transactionId}/retry-post`,
    {
      method: "POST",
      token: options.token,
      organizationId: options.organizationId,
      body: options.voucher_date ? { voucher_date: options.voucher_date } : {},
    },
  );
}

export interface ApprovalHistoryEventRecord {
  id: string;
  organization_id: string;
  workflow_instance_id: string;
  stage_name: string;
  action: string;
  from_status: string | null;
  to_status: string;
  actor_user_id: string | null;
  actor_role: string | null;
  comment: string | null;
  reason: string | null;
  created_at: string;
}

export interface WorkflowTaskExecutionRecord {
  id: string;
  workflow_instance_id: string;
  task_key: string;
  task_name: string;
  task_type: string;
  sequence_order: number;
  status: string;
  attempts: number;
  max_retries: number;
  timeout_seconds: number;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface WorkflowInstanceRecord {
  id: string;
  organization_id: string;
  definition_id: string;
  resource_type: string;
  resource_id: string;
  title: string;
  amount: string;
  currency: string;
  status: string;
  required_stages: string[];
  completed_stages: string[];
  submitted_by_user_id: string;
  assigned_reviewer_id: string | null;
  assigned_checker_id: string | null;
  submission_count: number;
  rejection_reason: string | null;
  scheduled_at: string | null;
  created_at: string;
  updated_at: string;
  history: ApprovalHistoryEventRecord[];
  tasks: WorkflowTaskExecutionRecord[];
}

export interface TradeTransactionRecord {
  id: string;
  organization_id: string;
  source_document_id: string;
  original_document_type: string;
  accounting_interpretation: string;
  flow_side: "sales" | "purchase" | "compliance";
  channel: "upload" | "email" | "whatsapp_business";
  document_number: string | null;
  document_date: string | null;
  due_date: string | null;
  party_name: string | null;
  party_gstin: string | null;
  matched_party_ledger: string | null;
  party_match_confidence: number;
  party_match_status: string;
  suggested_base_ledger: string | null;
  suggested_tax_ledgers: Record<string, string>;
  ledger_mapping_status: string;
  matched_stock_items: Array<{
    description: string;
    hsn_sac: string | null;
    quantity: string | null;
    unit_price: string | null;
    taxable_amount: string | null;
    matched_stock_item: string | null;
    match_confidence: number;
  }>;
  taxable_amount: string;
  cgst_amount: string;
  sgst_amount: string;
  igst_amount: string;
  total_amount: string;
  tally_connection_id: string | null;
  tally_voucher_id: string | null;
  workflow_instance_id: string | null;
  linked_order_id: string | null;
  status: string;
  validation_warnings: Array<{ code: string; message: string }>;
  posting_result: Record<string, unknown> | null;
  order_record?: {
    id: string;
    order_type: string;
    order_number: string | null;
    status: string;
    total_amount: string;
  } | null;
  eway_bill?: {
    id: string;
    ewb_number: string | null;
    vehicle_no: string | null;
    transporter_id: string | null;
    linked_invoice_number: string | null;
    linked_trade_transaction_id: string | null;
    link_status: string;
  } | null;
  created_at: string;
}

export interface IngestionChannelConfigRecord {
  id: string;
  channel_type: "email" | "whatsapp_business";
  is_enabled: boolean;
  inbox_address: string | null;
  whatsapp_phone_number_id: string | null;
  allowed_senders: string[];
}

export async function uploadTradeDocument(
  file: File,
  options: { token: string; organizationId: string },
): Promise<TradeTransactionRecord> {
  const formData = new FormData();
  formData.append("file", file);

  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/accounting/automation/upload`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
      body: formData,
    },
  );
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Upload failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as TradeTransactionRecord;
}

export interface JournalImportRowRecord {
  id: string;
  batch_id: string;
  row_number: number;
  entry_date: string | null;
  reference: string | null;
  description: string | null;
  raw_row: Record<string, unknown>;
  source_ledger_name: string | null;
  dr_cr: string | null;
  debit_amount: string;
  credit_amount: string;
  suggested_ledger: string | null;
  suggestion_confidence: number;
  suggestion_source: string;
  llm_suggestion: Record<string, unknown> | null;
  final_ledger: string | null;
  mapping_status: string;
  offset_ledger: string | null;
  is_duplicate: boolean;
  duplicate_of_row: number | null;
  is_excluded: boolean;
  validation_issues: { code: string; severity: string; message: string }[];
  is_valid: boolean;
}

export interface JournalDraftVoucherRecord {
  id: string;
  batch_id: string;
  tally_connection_id: string;
  tally_voucher_id: string | null;
  workflow_instance_id: string | null;
  voucher_reference: string;
  voucher_date: string;
  narration: string | null;
  debit_total: string;
  credit_total: string;
  entry_count: number;
  status: string;
  posting_result: Record<string, unknown> | null;
  created_at: string;
}

export interface JournalImportBatchRecord {
  id: string;
  organization_id: string;
  filename: string;
  available_sheets: string[];
  selected_sheet: string | null;
  header_row_index: number;
  detected_columns: string[];
  column_mapping: Record<string, string | null>;
  raw_preview_rows: unknown[][];
  grouping_mode: string;
  default_offset_ledger: string | null;
  use_llm_suggestions: boolean;
  debit_total: string;
  credit_total: string;
  total_rows: number;
  valid_rows: number;
  unmapped_rows: number;
  error_rows: number;
  duplicate_rows: number;
  is_balanced: boolean;
  validation_report: {
    debit_total?: string;
    credit_total?: string;
    variance?: string;
    is_balanced?: boolean;
    ready_for_draft?: boolean;
    coa_ledger_count?: number;
    ledger_creation_status?: string;
    ledger_creation_job_id?: string | null;
    ledger_creation_error?: string;
    created_ledgers?: { name: string; parent_name: string }[];
  };
  status: string;
  created_at: string;
  updated_at: string;
  rows: JournalImportRowRecord[];
  draft_vouchers: JournalDraftVoucherRecord[];
}

export interface JournalMappingRuleRecord {
  id: string;
  rule_name: string;
  match_field: string;
  pattern: string;
  is_regex: boolean;
  target_ledger_name: string;
  priority: number;
  is_active: boolean;
}

export interface TallyChartOfAccountsRecord {
  connection_id: string | null;
  connection_name: string | null;
  tally_company_name: string | null;
  ledgers: { name: string; parent_name: string | null; opening_balance: string }[];
  groups: { name: string; parent_name: string | null; is_revenue: boolean | null }[];
  sync_job_id: string | null;
}

export async function uploadJournalSpreadsheet(
  file: File,
  options: {
    token: string;
    organizationId: string;
    groupingMode?: string;
    defaultOffsetLedger?: string;
    useLlmSuggestions?: boolean;
  },
): Promise<JournalImportBatchRecord> {
  const formData = new FormData();
  formData.append("file", file);
  if (options.groupingMode) formData.append("grouping_mode", options.groupingMode);
  if (options.defaultOffsetLedger) {
    formData.append("default_offset_ledger", options.defaultOffsetLedger);
  }
  if (options.useLlmSuggestions) {
    formData.append("use_llm_suggestions", "true");
  }

  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/accounting/journals/upload`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
      body: formData,
    },
  );
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Upload failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as JournalImportBatchRecord;
}

export interface BankStatementTransactionRecord {
  id: string;
  statement_id: string;
  row_number: number;
  txn_date: string;
  description: string;
  reference_number: string | null;
  utr_number: string | null;
  invoice_reference: string | null;
  extracted_party_name: string | null;
  direction: "credit" | "debit";
  amount: string;
  running_balance: string | null;
  is_duplicate: boolean;
  reconciliation_status: string;
  matched_amount: string;
}

export interface BankStatementImportRecord {
  id: string;
  organization_id: string;
  bank_ledger_name: string | null;
  filename: string;
  file_format: string;
  total_transactions: number;
  matched_transactions: number;
  unmatched_transactions: number;
  duplicate_transactions: number;
  status: string;
  summary_metrics: Record<string, unknown>;
  created_at: string;
}

export interface AccountingReconciliationEntryRecord {
  id: string;
  source_kind: string;
  expected_direction: "credit" | "debit";
  entry_date: string;
  voucher_number: string | null;
  reference_number: string | null;
  party_name: string | null;
  narration: string | null;
  amount: string;
  matched_amount: string;
  reconciliation_status: string;
}

export interface ReconciliationMatchRecord {
  id: string;
  statement_id: string | null;
  match_type: "one_to_one" | "one_to_many" | "many_to_one";
  match_mode: string;
  status: string;
  confidence_score: number;
  explanation: {
    summary?: string;
    matched_signals?: string[];
    signals?: Record<string, number>;
    ledger_creation_status?: string;
    ledger_creation_job_id?: string | null;
    ledger_creation_error?: string;
    created_ledgers?: { name: string; parent_name: string }[];
  };
  bank_total_amount: string;
  accounting_total_amount: string;
  amount_difference: string;
  date_difference_days: number;
  is_partial_payment: boolean;
  bank_ledger_name: string | null;
  tally_voucher_id: string | null;
  workflow_instance_id: string | null;
  posting_result: Record<string, unknown> | null;
  bank_transactions: BankStatementTransactionRecord[];
  accounting_entries: AccountingReconciliationEntryRecord[];
}

export interface ReconciliationWorkspaceData {
  statement: BankStatementImportRecord | null;
  bank_transactions: BankStatementTransactionRecord[];
  accounting_entries: AccountingReconciliationEntryRecord[];
  matches: ReconciliationMatchRecord[];
  summary: {
    matched_count?: number;
    suggested_count?: number;
    unmatched_bank_count?: number;
    unmatched_accounting_count?: number;
    duplicate_bank_count?: number;
    partial_payment_count?: number;
    many_to_one_count?: number;
  };
}

export async function uploadBankStatementFile(
  file: File,
  options: { token: string; organizationId: string; bankLedgerName?: string },
): Promise<BankStatementImportRecord> {
  const formData = new FormData();
  formData.append("file", file);
  if (options.bankLedgerName) {
    formData.append("bank_ledger_name", options.bankLedgerName);
  }
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/reconciliation/statements/upload`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
      body: formData,
    },
  );
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Upload failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as BankStatementImportRecord;
}

export interface AgingBucketTotalsRecord {
  not_due: string;
  days_0_30: string;
  days_31_60: string;
  days_61_90: string;
  above_90: string;
  total_outstanding: string;
}

export interface AgingPartySummaryRecord extends AgingBucketTotalsRecord {
  party_name: string;
  side: "receivable" | "payable";
  invoice_count: number;
  original_total: string;
  paid_total: string;
}

export interface AgingInvoiceRecordItem {
  id: string;
  side: "receivable" | "payable";
  party_name: string;
  invoice_number: string;
  invoice_date: string;
  payment_terms_text: string;
  payment_terms_days: number;
  due_date: string;
  original_amount: string;
  paid_amount: string;
  outstanding_amount: string;
  status: string;
  overdue_days: number;
  days_until_due: number;
  aging_bucket: string;
}

export interface AgingPaymentHistoryItem {
  id: string;
  side: "receivable" | "payable";
  party_name: string;
  voucher_reference: string;
  payment_date: string;
  amount: string;
  allocated_invoice_numbers: string[];
  narration: string | null;
}

export interface AgingAlertRecord {
  aging_invoice_id: string;
  side: "receivable" | "payable";
  party_name: string;
  invoice_number: string;
  due_date: string;
  outstanding_amount: string;
  overdue_days: number;
  days_until_due: number;
  aging_bucket: string;
  alert_type: string;
  severity: string;
}

export interface PaymentReminderScheduleRecord {
  id: string;
  aging_invoice_id: string;
  channel: "email" | "whatsapp_business";
  recipient: string;
  reminder_kind: string;
  scheduled_for: string;
  status: string;
  sent_at: string | null;
  stopped_reason: string | null;
}

export interface AgingDashboardData {
  as_of_date: string;
  receivable_summary: AgingBucketTotalsRecord;
  payable_summary: AgingBucketTotalsRecord;
  customer_aging: AgingPartySummaryRecord[];
  vendor_aging: AgingPartySummaryRecord[];
  outstanding_receivables: AgingInvoiceRecordItem[];
  outstanding_payables: AgingInvoiceRecordItem[];
  payment_history: AgingPaymentHistoryItem[];
  upcoming_alerts: AgingAlertRecord[];
  overdue_alerts: AgingAlertRecord[];
  scheduled_reminders: PaymentReminderScheduleRecord[];
}

export async function downloadCustomerStatement(options: {
  token: string;
  organizationId: string;
  partyName: string;
  format: "pdf" | "xlsx";
  asOfDate?: string;
}): Promise<Blob> {
  const qs = new URLSearchParams({ format: options.format });
  if (options.asOfDate) qs.set("as_of_date", options.asOfDate);
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/reporting/aging/customers/${encodeURIComponent(
      options.partyName,
    )}/statement?${qs.toString()}`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to export statement (${response.status})`, response.status);
  }
  return response.blob();
}

export interface WorkOrderSitePhotoRecord {
  id: string;
  project_id: string;
  activity_id: string;
  filename: string;
  content_type: string;
  caption: string | null;
  created_at: string;
}

export interface WorkOrderActivityRecord {
  id: string;
  project_id: string;
  sequence_order: number;
  title: string;
  scope_description: string | null;
  unit: string;
  planned_quantity: string;
  completed_quantity: string;
  unit_price: string;
  assigned_employee_id: string | null;
  due_date: string | null;
  status: string;
  remarks: string | null;
  photos: WorkOrderSitePhotoRecord[];
}

export interface WorkOrderMeasurementRecord {
  id: string;
  project_id: string;
  revision_number: number;
  taxable_amount: string;
  gst_rate: string;
  gst_amount: string;
  total_amount: string;
  status: string;
  rejection_reason: string | null;
  created_at: string;
}

export interface WorkOrderBillingItemRecord {
  id: string;
  project_id: string;
  measurement_sheet_id: string;
  invoice_number: string;
  invoice_date: string;
  due_date: string;
  total_amount: string;
  status: string;
  receivable_aging: AgingInvoiceRecordItem | null;
}

export interface WorkOrderProjectRecord {
  id: string;
  work_order_number: string;
  work_order_date: string;
  due_date: string | null;
  customer_name: string;
  scope_of_work: string;
  payment_terms: string | null;
  total_contract_value: string;
  status: string;
  completion_percentage: number;
  activities: WorkOrderActivityRecord[];
  measurement_sheets: WorkOrderMeasurementRecord[];
  billings: WorkOrderBillingItemRecord[];
}

export interface ManagerWorkOrderOverview {
  total_projects: number;
  pending_sales_order_reviews: number;
  active_projects: number;
  pending_activities: number;
  pending_measurements: number;
  billed_value_total: string;
  projects: WorkOrderProjectRecord[];
}

export async function uploadWorkOrderFile(
  file: File,
  options: { token: string; organizationId: string },
): Promise<WorkOrderProjectRecord> {
  const formData = new FormData();
  formData.append("file", file);
  const response = await fetch(`${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/work-orders/upload`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${options.token}`,
      "X-Organization-ID": options.organizationId,
    },
    body: formData,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Upload failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as WorkOrderProjectRecord;
}

export async function uploadWorkOrderSitePhoto(
  activityId: string,
  file: File,
  options: { token: string; organizationId: string; caption?: string },
): Promise<WorkOrderSitePhotoRecord> {
  const formData = new FormData();
  formData.append("file", file);
  if (options.caption) formData.append("caption", options.caption);
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/work-orders/activities/${activityId}/photos`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
      body: formData,
    },
  );
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Photo upload failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as WorkOrderSitePhotoRecord;
}

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(message: string, status: number, code = "API_ERROR") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export async function apiFetch<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    token?: string | null;
    organizationId?: string | null;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (options.token) {
    headers.Authorization = `Bearer ${options.token}`;
  }
  if (options.organizationId) {
    headers["X-Organization-ID"] = options.organizationId;
  }

  const response = await fetch(`${clientEnv.NEXT_PUBLIC_API_URL}${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    cache: "no-store",
  });

  if (response.status === 204) {
    return undefined as T;
  }

  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      String(payload.message ?? `Request failed (${response.status})`),
      response.status,
      String(payload.code ?? `HTTP_${response.status}`),
    );
  }
  return payload as T;
}

export async function fetchBackendHealth(): Promise<HealthStatus> {
  return apiFetch<HealthStatus>("/health");
}

export interface TdsRuleItem {
  id: string;
  rule_code: string;
  section_code: string;
  version: number;
  title: string;
  description: string | null;
  effective_from: string;
  effective_to: string | null;
  rate_percent: string;
  higher_rate_no_pan_percent: string | null;
  single_transaction_threshold: string;
  annual_cumulative_threshold: string;
  due_day_of_next_month: number;
  march_due_day: number;
  conditions: Record<string, unknown>;
  is_active: boolean;
}

export interface TdsInvoiceEntryItem {
  id: string;
  monthly_summary_id: string | null;
  invoice_number: string;
  invoice_date: string;
  period_month: string;
  financial_year: string;
  party_name: string;
  party_pan: string | null;
  payee_type: string;
  expense_ledger_name: string | null;
  matched_section_code: string | null;
  matched_rule_code: string | null;
  matched_rule_version: number | null;
  gross_amount: string;
  taxable_base_amount: string;
  applicable_rate_percent: string;
  threshold_reason: string | null;
  computed_tds_amount: string;
  tally_deducted_tds_amount: string;
  variance_amount: string;
  deduction_status: string;
  is_duplicate: boolean;
  duplicate_reason: string | null;
  payment_due_date: string;
  verification_status: string;
}

export interface TdsSectionBreakdownRecord {
  section_code: string;
  invoice_count: number;
  taxable_base_amount: string;
  computed_tds_amount: string;
  tally_deducted_tds_amount: string;
  shortfall_amount: string;
  missing_tds_count: number;
}

export interface TdsMonthlySummaryItem {
  id: string;
  financial_year: string;
  period_month: string;
  payment_due_date: string;
  total_invoices_scanned: number;
  invoices_with_tds: number;
  invoices_missing_tds: number;
  duplicate_invoices_count: number;
  total_taxable_base: string;
  total_computed_tds: string;
  total_tally_deducted_tds: string;
  total_shortfall_tds: string;
  total_paid_tds: string;
  section_breakdown: TdsSectionBreakdownRecord[];
  verification_status: string;
  verification_notes: string | null;
  payment_status: string;
  payment_recorded_in_tally: boolean;
  challan_number: string | null;
  bsr_code: string | null;
  payment_date: string | null;
}

export interface TdsReminderItem {
  id: string;
  monthly_summary_id: string;
  channel: "email" | "whatsapp_business";
  recipient: string;
  reminder_kind: string;
  scheduled_for: string;
  status: string;
  stopped_reason: string | null;
}

export interface TdsDashboardData {
  as_of_date: string;
  active_rules_count: number;
  total_entries: number;
  invoices_with_tds_count: number;
  invoices_missing_tds_count: number;
  duplicate_invoices_count: number;
  total_computed_tds: string;
  total_tally_deducted_tds: string;
  total_shortfall_tds: string;
  monthly_summaries: TdsMonthlySummaryItem[];
  invoices: TdsInvoiceEntryItem[];
  reminders: TdsReminderItem[];
}

export async function downloadTdsReport(options: {
  token: string;
  organizationId: string;
  format: "pdf" | "xlsx";
  periodMonth?: string;
}): Promise<Blob> {
  const qs = new URLSearchParams({ format: options.format });
  if (options.periodMonth) qs.set("period_month", options.periodMonth);
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/tds/reports/export?${qs.toString()}`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to export TDS report (${response.status})`, response.status);
  }
  return response.blob();
}

export interface GstRuleItem {
  id: string;
  rule_code: string;
  rule_category: string;
  version: number;
  title: string;
  effective_from: string;
  effective_to: string | null;
  parameters: Record<string, unknown>;
  is_active: boolean;
}

export interface GstReconRunItem {
  id: string;
  return_period: string;
  as_of_date: string;
  total_items_checked: number;
  matched_count: number;
  exception_count: number;
  match_accuracy_percent: string;
  total_itc_claimed_books: string;
  total_itc_eligible: string;
  total_itc_ineligible: string;
  total_itc_reversal_required: string;
  total_tax_variance: string;
  rule_versions_used: Record<string, string>;
  review_status: string;
}

export interface GstReconFindingItem {
  id: string;
  check_category: string;
  discrepancy_type: string;
  discrepancy_flags: string[];
  invoice_number: string;
  party_name: string | null;
  book_tax_amount: string;
  portal_tax_amount: string;
  tax_variance: string;
  itc_status: string;
  eligible_itc_amount: string;
  ineligible_itc_amount: string;
  itc_reversal_amount: string;
  explanation: string;
  accountant_decision: string;
}

export interface GstNoticeItem {
  id: string;
  filename: string;
  notice_number: string;
  notice_type: string;
  section_invoked: string | null;
  gstin: string | null;
  tax_period: string | null;
  issue_date: string;
  response_due_date: string;
  demanded_tax_amount: string;
  discrepancy_summary: Record<string, unknown>[];
  status: string;
}

export interface GstDashboardData {
  active_rules_count: number;
  dataset_counts: Record<string, number>;
  latest_run: GstReconRunItem | null;
  runs: GstReconRunItem[];
  items: GstReconFindingItem[];
  notices: GstNoticeItem[];
}

export async function uploadGstDatasetFile(options: {
  token: string;
  organizationId: string;
  sourceType: string;
  returnPeriod: string;
  file: File;
}): Promise<unknown> {
  const form = new FormData();
  form.append("source_type", options.sourceType);
  form.append("return_period", options.returnPeriod);
  form.append("file", options.file);
  const response = await fetch(`${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/gst/datasets/upload`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${options.token}`,
      "X-Organization-ID": options.organizationId,
    },
    body: form,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(String(payload.message ?? "Dataset upload failed"), response.status);
  }
  return payload;
}

export async function uploadGstNoticeFile(options: {
  token: string;
  organizationId: string;
  file: File;
}): Promise<GstNoticeItem> {
  const form = new FormData();
  form.append("file", options.file);
  const response = await fetch(`${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/gst/notices/upload`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${options.token}`,
      "X-Organization-ID": options.organizationId,
    },
    body: form,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(String(payload.message ?? "Notice upload failed"), response.status);
  }
  return payload as GstNoticeItem;
}

export async function downloadGstReport(options: {
  token: string;
  organizationId: string;
  runId: string;
  format: "pdf" | "xlsx";
}): Promise<Blob> {
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/gst/runs/${options.runId}/export?format=${options.format}`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to export GST report (${response.status})`, response.status);
  }
  return response.blob();
}

export interface PayrollEmployeeItem {
  id: string;
  employee_code: string;
  full_name: string;
  email: string | null;
  phone: string | null;
  department: string | null;
  designation: string | null;
  joining_date: string;
  is_active: boolean;
  work_mode: string;
  pf_enabled: boolean;
  pf_employee_rate_percent: string;
  pf_employer_rate_percent: string;
  pf_wage_ceiling: string;
  pf_restrict_to_ceiling: boolean;
  esi_enabled: boolean;
  esi_employee_rate_percent: string;
  esi_employer_rate_percent: string;
  esi_gross_ceiling: string;
  pt_enabled: boolean;
  pt_state: string;
  pt_monthly_override: string | null;
  tax_rate_percent: string;
  paid_leave_balance: string;
  basic_salary: string;
  hra_amount: string;
  special_allowance: string;
  other_allowances: string;
  other_fixed_deductions: string;
  kyc_status: string;
  kyc_verified_name: string | null;
}

export interface PayrollLeaveItem {
  id: string;
  employee_id: string;
  start_date: string;
  end_date: string;
  leave_type: string;
  days_count: string;
  reason: string | null;
  status: string;
}

export interface PayrollPayslipItem {
  id: string;
  employee_id: string;
  pay_period: string;
  employee_code: string;
  employee_name: string;
  calendar_days: number;
  working_days: string;
  paid_leave_days: string;
  unpaid_leave_days: string;
  payable_days: string;
  basic_earned: string;
  hra_earned: string;
  special_allowance_earned: string;
  other_allowances_earned: string;
  gross_salary: string;
  leave_deduction_amount: string;
  pf_employee: string;
  pf_employer: string;
  esi_employee: string;
  esi_employer: string;
  professional_tax: string;
  other_deductions: string;
  total_deductions: string;
  net_salary: string;
  calculation_notes: Record<string, unknown>;
  notification_sent: boolean;
}

export interface PayrollRunItem {
  id: string;
  pay_period: string;
  run_date: string;
  tally_voucher_id: string | null;
  total_employees: number;
  total_gross_salary: string;
  total_pf_employee: string;
  total_esi_employee: string;
  total_professional_tax: string;
  total_deductions: string;
  total_net_salary: string;
  salary_voucher_preview: {
    external_reference?: string;
    total_amount?: string;
    entries?: { ledger_name: string; amount: string; is_debit: boolean }[];
  };
  status: string;
  payslips: PayrollPayslipItem[];
}

export interface PayrollAttendanceItem {
  id: string;
  employee_id: string;
  employee_code: string | null;
  employee_name: string | null;
  attendance_date: string;
  status: string;
  source: string;
  work_mode: string;
  hours_worked: string;
  is_manual_correction: boolean;
  remarks: string | null;
}

export interface TimeTrackerConfigRecord {
  id: string;
  organization_id: string;
  provider: string;
  is_enabled: boolean;
  api_base_url: string | null;
  workspace_id: string | null;
  has_api_key: boolean;
  default_wfh_tag: string;
  last_synced_at: string | null;
  last_sync_count: number;
  last_sync_error: string | null;
}

export interface PayrollDashboardData {
  employees_count: number;
  employees: PayrollEmployeeItem[];
  leave_requests: PayrollLeaveItem[];
  runs: PayrollRunItem[];
  attendance_records: PayrollAttendanceItem[];
  time_tracker_config: TimeTrackerConfigRecord | null;
}

async function uploadPayrollSheet(options: {
  token: string;
  organizationId: string;
  path: string;
  file: File;
  fallbackErr: string;
}): Promise<unknown> {
  const form = new FormData();
  form.append("file", options.file);
  const response = await fetch(`${clientEnv.NEXT_PUBLIC_API_URL}${options.path}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${options.token}`,
      "X-Organization-ID": options.organizationId,
    },
    body: form,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(String(payload.message ?? options.fallbackErr), response.status);
  }
  return payload;
}

export async function downloadSampleEmployeesFile(options: {
  token: string;
  organizationId: string;
  format: "csv" | "xlsx";
}): Promise<Blob> {
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/payroll/employees/sample?format=${options.format}`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to download sample roster (${response.status})`, response.status);
  }
  return response.blob();
}

export function uploadPayrollEmployeesFile(options: {
  token: string;
  organizationId: string;
  file: File;
}): Promise<unknown> {
  return uploadPayrollSheet({
    ...options,
    path: "/api/v1/payroll/employees/import",
    fallbackErr: "Employee sheet import failed",
  });
}

export async function downloadSampleAttendanceFile(options: {
  token: string;
  organizationId: string;
  format: "csv" | "xlsx" | "pdf";
}): Promise<Blob> {
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/payroll/attendance/sample?format=${options.format}`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to download sample timesheet (${response.status})`, response.status);
  }
  return response.blob();
}

export function uploadPayrollAttendanceFile(options: {
  token: string;
  organizationId: string;
  file: File;
}): Promise<unknown> {
  return uploadPayrollSheet({
    ...options,
    path: "/api/v1/payroll/attendance/import",
    fallbackErr: "Attendance import failed",
  });
}

export function uploadPayrollPacketPdf(options: {
  token: string;
  organizationId: string;
  file: File;
}): Promise<{
  employees_created: number;
  attendance_records_seeded: number;
  leave_requests_seeded: number;
  payroll_run_id: string;
  pay_period: string;
}> {
  return uploadPayrollSheet({
    ...options,
    path: "/api/v1/payroll/import-packet-pdf",
    fallbackErr: "Payroll PDF packet import failed",
  }) as Promise<{
    employees_created: number;
    attendance_records_seeded: number;
    leave_requests_seeded: number;
    payroll_run_id: string;
    pay_period: string;
  }>;
}

export async function downloadPayslipPdf(options: {
  token: string;
  organizationId: string;
  payslipId: string;
}): Promise<Blob> {
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/payroll/payslips/${options.payslipId}/pdf`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to export payslip (${response.status})`, response.status);
  }
  return response.blob();
}

export async function downloadPayrollReport(options: {
  token: string;
  organizationId: string;
  runId: string;
  format: "pdf" | "xlsx";
}): Promise<Blob> {
  const response = await fetch(
    `${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/payroll/runs/${options.runId}/export?format=${options.format}`,
    {
      headers: {
        Authorization: `Bearer ${options.token}`,
        "X-Organization-ID": options.organizationId,
      },
    },
  );
  if (!response.ok) {
    throw new ApiError(`Failed to export payroll report (${response.status})`, response.status);
  }
  return response.blob();
}

// --- Unified Overview Dashboard, Audit Logs, Material Indents & Integrations ---

export interface OverviewPendingApprovalItem {
  id: string;
  title: string;
  source?: string;
  status?: string;
  module?: string;
  stage?: string;
  amount?: string;
  created_at: string;
  href: string;
}

export interface OverviewFailedExecutionItem {
  id: string;
  source: string;
  title: string;
  error: string;
  occurred_at: string;
  href: string;
}

export interface OverviewObligationItem {
  id: string;
  category: string;
  party: string;
  reference: string;
  due_date: string;
  amount: string;
  status: string;
  href: string;
}

export interface OverviewActivityItem {
  id: string;
  action: string;
  resource_type: string;
  resource_id: string;
  created_at: string;
  details: Record<string, unknown>;
}

export interface OverviewCashflowPoint {
  period: string;
  sales: number;
  purchases: number;
}

export interface UnifiedOverviewResponse {
  as_of_date: string;
  total_sales: string;
  sales_count: number;
  total_purchases: string;
  purchases_count: number;
  total_receivables: string;
  overdue_receivables: string;
  open_receivables_count: number;
  total_payables: string;
  overdue_payables: string;
  open_payables_count: number;
  pending_approvals_count: number;
  pending_approvals: OverviewPendingApprovalItem[];
  failed_executions_count: number;
  failed_executions: OverviewFailedExecutionItem[];
  reconciliation_status: {
    bank_statements_count: number;
    bank_total_transactions: number;
    bank_matched_transactions: number;
    bank_unmatched_transactions: number;
    bank_match_percent: number;
    gst_latest_period: string | null;
    gst_accuracy_percent: number | null;
    gst_exceptions_count: number;
    gst_eligible_itc: string;
  };
  tally_connections_online: number;
  tally_connections_total: number;
  upcoming_obligations: OverviewObligationItem[];
  recent_activity: OverviewActivityItem[];
  monthly_cashflow: OverviewCashflowPoint[];
}

export interface AuditLogItem {
  id: string;
  organization_id: string;
  actor_user_id: string | null;
  action: string;
  resource_type: string;
  resource_id: string;
  request_id: string | null;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  created_at: string;
}

export interface AuditLogPage {
  total: number;
  page: number;
  page_size: number;
  items: AuditLogItem[];
}

export interface MaterialIndentItem {
  id: string;
  source_document_id: string;
  order_type: string;
  order_number: string | null;
  order_date: string | null;
  due_date: string | null;
  party_name: string | null;
  line_items: Array<Record<string, unknown>>;
  total_amount: string;
  status: string;
  created_at: string;
}

export interface TallyConnectionItem {
  id: string;
  organization_id: string;
  company_id: string | null;
  name: string;
  tally_company_name: string | null;
  tally_company_guid: string | null;
  tally_version: string | null;
  agent_hostname: string | null;
  token_prefix: string;
  status: string;
  last_heartbeat_at: string | null;
  last_error: string | null;
  is_active: boolean;
  created_at: string;
}

export interface TallySyncJobItem {
  id: string;
  organization_id: string;
  connection_id: string;
  operation: string;
  direction: string;
  status: string;
  external_reference: string | null;
  attempts: number;
  max_attempts: number;
  error_message: string | null;
  created_at: string;
}

export interface TallyIntegrationLogItem {
  id: string;
  connection_id: string;
  job_id: string | null;
  level: string;
  event_type: string;
  operation: string | null;
  message: string;
  duration_ms: number | null;
  created_at: string;
}

export interface IngestionChannelItem {
  id: string;
  organization_id: string;
  channel_type: "email" | "whatsapp_business" | "upload";
  is_enabled: boolean;
  inbox_address: string | null;
  whatsapp_phone_number_id: string | null;
  allowed_senders: string[];
  default_company_id: string | null;
  default_tally_connection_id: string | null;
  created_at: string;
}

export interface EmailMailboxConfigRecord {
  id: string;
  organization_id: string;
  is_enabled: boolean;
  auto_poll_enabled: boolean;
  imap_host: string;
  imap_port: number;
  email_address: string;
  has_app_password: boolean;
  mailbox_folder: string;
  allowed_senders: string[];
  subject_filter: string | null;
  mark_as_read: boolean;
  default_company_id: string | null;
  default_tally_connection_id: string | null;
  last_synced_uid: number | null;
  last_synced_at: string | null;
  last_sync_status: string | null;
  last_sync_error: string | null;
  last_sync_count: number;
  created_at: string;
  updated_at: string;
}

export interface EmailMailboxSyncResult {
  emails_checked: number;
  attachments_processed: number;
  duplicates_skipped: number;
  skipped_reasons: string[];
  errors: string[];
  last_synced_uid: number | null;
  created_transaction_ids: string[];
}

export function fetchUnifiedOverview(token: string, organizationId: string, asOfDate?: string) {
  const qs = asOfDate ? `?as_of_date=${encodeURIComponent(asOfDate)}` : "";
  return apiFetch<UnifiedOverviewResponse>(`/api/v1/reporting/overview${qs}`, {
    token,
    organizationId,
  });
}

export function seedDevelopmentDemo(token: string, organizationId: string) {
  return apiFetch<{ seeded: boolean; message: string; overview: UnifiedOverviewResponse }>(
    "/api/v1/reporting/demo-seed",
    {
      method: "POST",
      token,
      organizationId,
    },
  );
}

export function fetchAuditLogs(
  token: string,
  organizationId: string,
  params: {
    action?: string;
    resource_type?: string;
    search?: string;
    sort_dir?: "asc" | "desc";
    page?: number;
    page_size?: number;
  } = {},
) {
  const sp = new URLSearchParams();
  if (params.action) sp.set("action", params.action);
  if (params.resource_type) sp.set("resource_type", params.resource_type);
  if (params.search) sp.set("search", params.search);
  if (params.sort_dir) sp.set("sort_dir", params.sort_dir);
  if (params.page) sp.set("page", String(params.page));
  if (params.page_size) sp.set("page_size", String(params.page_size));
  const qs = sp.toString();
  return apiFetch<AuditLogPage>(`/api/v1/audit/logs${qs ? `?${qs}` : ""}`, {
    token,
    organizationId,
  });
}

export function fetchMaterialIndents(token: string, organizationId: string) {
  return apiFetch<MaterialIndentItem[]>("/api/v1/accounting/material-indents", {
    token,
    organizationId,
  });
}

export function createMaterialIndent(
  token: string,
  organizationId: string,
  payload: {
    order_number: string;
    department: string;
    required_by_date: string;
    item_description: string;
    unit: string;
    quantity: string;
    estimated_unit_price: string;
  },
) {
  return apiFetch<MaterialIndentItem>("/api/v1/accounting/material-indents", {
    method: "POST",
    token,
    organizationId,
    body: payload,
  });
}

export function decideMaterialIndent(
  token: string,
  organizationId: string,
  indentId: string,
  approve: boolean,
) {
  return apiFetch<MaterialIndentItem>(`/api/v1/accounting/material-indents/${indentId}/decision`, {
    method: "POST",
    token,
    organizationId,
    body: { approve },
  });
}
