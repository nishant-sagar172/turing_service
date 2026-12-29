// Types mirroring turing_service backend response/request schemas.

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
}

export interface VoiceEngineStatus {
  voice_engine: string;
  base_url: string;
  account?: Record<string, unknown> | null;
  detail?: string | null;
}

export interface AgentVariables {
  agent_id: string;
  required: string[];
  optional: string[];
  system_injected: string[];
  all_prompt_variables: string[];
}

// Mirrors app/schemas/phone_numbers.py::PhoneNumber — every field is
// genuinely optional on the backend model (extra="allow" preserves any
// additional Bolna fields at runtime, but nothing in the frontend reads them
// by name, so there is no typed field to add here).
export interface PhoneNumber {
  id?: string | null;
  phone_number?: string | null;
  agent_id?: string | null;
  telephony_provider?: string | null;
  rented?: boolean | null;
  price?: string | null;
  renewal_at?: string | null;
}

export interface PhoneNumbersResponse {
  default_from_number?: string | null;
  phone_numbers: PhoneNumber[];
}

export interface MakeCallRequest {
  agent_id: string;
  recipient_phone_number: string;
  from_phone_number?: string;
  user_data?: Record<string, unknown>;
  scheduled_at?: string;
  workflow_code?: string;
}

export interface MakeCallResponse {
  message?: string;
  status?: string;
  execution_id?: string;
}

/** Selectable calling workflow, served from the backend registry.
 *  `workflow_code` mirrors Kalaam's workflows.workflow_code. */
export interface WorkflowOption {
  workflow_code: string;
  label: string;
  description: string;
  is_default: boolean;
}

// ── Admin types ──────────────────────────────────────────────────────────────

export interface ClientSummary {
  id: string;
  name: string;
  slug: string;
  contact_email?: string | null;
  status: string;
  created_at: string;
  approved_at?: string | null;
}

export interface KeySummary {
  id: string;
  key_prefix: string;
  label?: string | null;
  status: string;
  last_used_at?: string | null;
  created_at: string;
}

export interface ClientConfig {
  default_from_number?: string | null;
  webhook_url?: string | null;
  webhook_secret_set?: boolean;
  webhook_secret?: string | null;
  validate_agent_variables?: boolean;
  voice_engine_api_key_set?: boolean;
  voice_engine_api_key?: string;
  /** The voice engine account its key belongs to, known after a sync. */
  voice_account_id?: string | null;
  voice_engine_timeout_seconds?: number;
  voice_engine_max_attempts?: number;
  voice_engine_retry_delay_seconds?: number;
  /** Hours of the day (0-23) calls may be placed in. */
  call_start_hour?: number;
  call_end_hour?: number;
  analysis_llm_provider?: string | null;
  analysis_llm_model?: string | null;
  analysis_llm_api_key_set?: boolean;
  analysis_llm_api_key?: string;
  google_api_key_set?: boolean;
  google_api_key?: string;
  analysis_max_tokens?: number;
  /** Fallback workflow for batches that do not set one, and for single calls. */
  default_workflow_code?: string | null;
}

export interface CatalogAgent {
  voice_agent_id: string;
  voice_account_id?: string | null;
  agent_name?: string | null;
  agent_status?: string | null;
  is_present: boolean;
  last_synced_at?: string | null;
}

export interface ClientAgent {
  voice_agent_id: string;
  enabled: boolean;
  display_name?: string | null;
  variable_overrides?: Record<string, string> | null;
  agent_name?: string | null;
  is_present?: boolean | null;
}

export interface PhoneNumberCatalogEntry {
  id: string;
  voice_account_id?: string | null;
  phone_number: string;
  telephony_provider?: string | null;
  rented?: boolean | null;
  renewal_at?: string | null;
  is_present: boolean;
  last_synced_at?: string | null;
}

export interface ClientPhoneNumberEntry {
  id: string;
  phone_number: string;
  telephony_provider?: string | null;
  rented?: boolean | null;
  is_present: boolean;
}

export interface PhoneNumberSyncResult {
  synced: number;
  removed: number;
  /** Customer IDs whose voice engine account gave no answer. */
  not_read: string[];
}

export interface ApproveResult {
  client_id: string;
  status: string;
  api_key: string;
}

export interface SyncResult {
  synced: number;
  removed: number;
  /** Customer IDs whose voice engine account gave no answer. */
  not_read: string[];
}

export interface ClientBatchSummary {
  id: string;
  voice_batch_id: string | null;
  agent_id: string;
  status: string;
  total_count: number;
  scheduled_at: string | null;
  created_at: string;
}

// ── Portal (me) types ────────────────────────────────────────────────────────

// ── Analysis types ────────────────────────────────────────────────────────────

export interface CallAnalysisResult {
  call_outcome: string | null;
  disposition_status: string | null;
  sub_status: string | null;
  workflow_code: string | null;
  summary: string | null;
  reason: string | null;
  requests: string[];
  urgency: string | null;
  confidence: number | null;
  symptoms_reported: string[] | null;
  model_used: string | null;
  analyzed_at: string | null;
}

export interface CallListItem {
  call_id: string;
  agent_id: string | null;
  batch_id: string | null;
  contact_number: string | null;
  from_number: string | null;
  status: string;
  duration: number | null;
  cost: number | null;
  hangup_reason: string | null;
  recording_url: string | null;
  created_at: string;
  analysis: CallAnalysisResult | null;
}

export interface CallDetail extends CallListItem {
  transcript: string | null;
  extracted_data: Record<string, unknown> | null;
  patient_ref: string | null;
  retry_count: number;
}

export interface CallListResponse {
  items: CallListItem[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

// ── Analytics types ───────────────────────────────────────────────────────────

export interface CallVolumeStats {
  total: number;
  connected: number;
  not_connected: number;
  pending: number;
  connection_rate: number;
}

export interface DurationStats {
  total_seconds: number;
  avg_seconds: number | null;
  p50_seconds: number | null;
  p90_seconds: number | null;
}

export interface CostStats {
  total: number;
  avg_per_call: number | null;
  avg_per_connected: number | null;
}

export interface OutcomeCount {
  count: number;
  pct_of_analyzed: number;
}

/**
 * Two resolutions of the same analysed calls, keyed by the values present in
 * the data so the taxonomy can grow without a type change. `by_disposition_status`
 * is the rollup of `by_call_outcome` — summing the two together double-counts.
 */
export interface OutcomeBreakdown {
  analyzed_count: number;
  coverage_pct: number;
  by_call_outcome: Record<string, OutcomeCount>;
  by_disposition_status: Record<string, OutcomeCount>;
}

export interface RetryStats {
  calls_with_retry: number;
  avg_retries: number | null;
}

export interface AnalyticsPeriod {
  from: string | null;
  to: string | null;
}

export interface AnalyticsOverview {
  period: AnalyticsPeriod;
  call_volume: CallVolumeStats;
  duration: DurationStats;
  cost: CostStats;
  outcomes: OutcomeBreakdown;
  not_connected_breakdown: Record<string, number>;
  retry_stats: RetryStats;
}

export interface AgentStats {
  agent_id: string;
  call_volume: CallVolumeStats;
  duration: DurationStats;
  cost: CostStats;
  outcomes: OutcomeBreakdown;
}

export interface BatchStats {
  batch_id: string;
  batch_status: string | null;
  scheduled_at: string | null;
  total_recipients: number | null;
  call_volume: CallVolumeStats;
  duration: DurationStats;
  cost: CostStats;
  outcomes: OutcomeBreakdown;
}

export interface TimeseriesPoint {
  date: string;
  total: number;
  connected: number;
  not_connected: number;
  by_call_outcome: Record<string, number>;
  /** The business rollup of `by_call_outcome` — the same calls, not extra ones. */
  by_disposition_status: Record<string, number>;
}
