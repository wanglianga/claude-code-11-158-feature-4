export type Role = "producer" | "reporter" | "host" | "director" | "editor" | "signatory" | "duty";

export interface User {
  id: string;
  name: string;
  role: Role;
  title: string;
  token: string;
}

export interface ReadinessReason {
  code: string;
  message: string;
  detail?: string;
}

export interface Readiness {
  ready: boolean;
  blocked: boolean;
  reasons: ReadinessReason[];
}

export interface OutlinePoint {
  key: string;
  label: string;
  sec: number;
}

export interface OutlineChange {
  key: string;
  label: string;
  old_sec: number;
  new_sec: number;
  removed: boolean;
  delta_sec: number;
}

export interface SafePoint {
  sec: number;
  label: string;
}

export interface Segment {
  id: string;
  seq: number;
  title: string;
  kind: string;
  owner_id: string;
  host_id: string;
  expected_sec: number;
  duration_sec: number;
  min_sec: number;
  can_withdraw: boolean;
  must_play: boolean;
  compressible: boolean;
  baseline_start_sec: number;
  baseline_end_sec: number;
  status: "planned" | "airing" | "aired" | "withdrawn" | "interrupted" | "missed";
  script_status: "draft" | "submitted" | "returned";
  script_text: string;
  script_version: number;
  script_submitted_sec: number | null;
  script_late: boolean;
  audio_ready: boolean;
  outline_status: "pending" | "confirmed" | "needs_reconfirm";
  outline_text: string;
  outline_points: OutlinePoint[];
  outline_diff: OutlineChange[];
  outline_version: number;
  outline_note: string | null;
  outline_confirmed_by: string | null;
  withdrawal_reason: string | null;
  disposition: string | null;
  unplayed_reason: string | null;
  note: string | null;
  resume_class: "talk" | "prerecorded" | "hardpoint";
  safe_points: SafePoint[];
  interrupted_offset_sec: number | null;
  resume_offset_sec: number | null;
  resume_note: string | null;
  resume_by: string | null;
  plan_start_sec?: number;
  plan_end_sec?: number;
  readiness: Readiness;
  outline_duration_sec: number;
  actual_start_sec?: number;
}

export interface Fact {
  id: number;
  segment_id: string;
  title: string;
  kind: string;
  seq: number;
  owner_name: string | null;
  plan_start_sec: number;
  plan_end_sec: number;
  actual_start_sec: number | null;
  actual_end_sec: number | null;
  script_snapshot: string;
  script_version: number;
  outline_snapshot: string;
  outline_version: number;
  started_by: string | null;
  stopped_by: string | null;
  interrupted: number;
  resumed_from_sec: number | null;
  note: string | null;
}

export interface EventItem {
  id: number;
  at_sec: number;
  actor_name: string | null;
  type: string;
  segment_id: string | null;
  message: string;
  detail?: unknown;
}

export interface Todo {
  id: number;
  text: string;
  segment_id: string | null;
  segment_title: string | null;
  created_by: string | null;
  creator_name: string | null;
  created_at_sec: number;
  status: "open" | "done";
  auto: number;
}

export interface Approval {
  id: number;
  mode: "compress" | "withdraw" | "manual" | "override";
  approved_by: string;
  at_sec: number;
  available_sec: number;
  summary: Record<string, unknown>;
  items: any[];
  note: string | null;
}

export interface ProposalItem {
  id: string;
  title: string;
  from_sec: number;
  to_sec: number;
  cut_sec: number;
  changes: OutlineChange[];
  outline_change_count: number;
  points_sum_before: number;
  points_sum_after: number;
  leftover_sec: number;
  preserved_full?: boolean;
  must_play?: boolean;
  plan_start_sec?: number;
  plan_end_sec?: number;
}

export interface Proposal {
  mode: "compress";
  feasible: boolean;
  reason: string | null;
  needed_sec?: number;
  remaining_sec?: number;
  total_after_sec?: number;
  gap_after_sec?: number;
  items: ProposalItem[];
  outline_change_count: number;
  present_count: number;
  withdrawn_count: number;
  summary?: string;
  schedule?: { id: string; title: string; duration_sec: number; plan_start_sec: number; plan_end_sec: number }[];
}

export interface Recovery {
  now_sec: number;
  remaining_sec: number;
  hardpoint_sec: number;
  total_sec: number;
  gap_sec: number;
  must_min_sec: number;
  unrecoverable: boolean;
  unrecoverable_reason: string | null;
  withdraw_candidates: {
    id: string; title: string; duration_sec: number; can_withdraw: boolean; must_play: boolean;
  }[];
  compressible_candidates: {
    id: string; title: string; duration_sec: number; min_sec: number; expected_sec: number; slack_sec: number;
  }[];
  proposal: Proposal;
  mode_note: string;
}

export interface Program {
  id: string;
  title: string;
  subtitle: string;
  air_date: string;
  hardpoint_label: string;
  hardpoint_sec: number;
  clock_sec: number;
  clock_running: boolean;
  clock_real_ms: number;
  now_sec: number;
  plan_anchor_sec: number;
  remaining_sec: number;
  state_version: number;
  override_requested: number;
  override_reason: string | null;
  override_by: string | null;
  override_at_sec: number | null;
}

// ---------------------------------------------------------------- emergency
export interface EmergencyOfficer {
  id: string;
  name: string;
  online: boolean;
  last_seen_ms: number;
}

export interface EmergencyStation {
  id: string;
  name: string;
  freq: string;
  source: "program" | "emergency";
  command_id: string | null;
  since_sec: number | null;
}

export interface EmergencyNotice {
  id: string;
  region: string;
  body: string;
  station_ids: string[];
  valid_from_sec: number;
  valid_to_sec: number;
  max_air_sec: number;
  version: number;
  status: "draft" | "signed" | "revoked" | "superseded";
  status_label: string;
  created_by: string;
  created_by_name: string;
  created_at_sec: number;
  signed_by: string | null;
  signed_by_name: string | null;
  signed_at_sec: number | null;
  supersedes_notice_id: string | null;
  superseded_by_notice_id: string | null;
  correction_note: string | null;
  revoked_reason: string | null;
  command_id: string | null;
  executable_note: string | null;
}

export interface EmergencyConsent {
  intent: "start" | "stop";
  officer_id: string;
  officer_name: string;
  at_sec: number;
  created_ms: number;
  consent_id: string;
}

export interface EmergencyCommand {
  id: string;
  notice_id: string;
  region: string;
  body: string;
  station_ids: string[];
  valid_from_sec: number;
  valid_to_sec: number;
  max_air_sec: number;
  body_hash: string;
  status: "signed" | "executing" | "completed" | "revoked" | "superseded" | "expired";
  status_label: string;
  signed_by: string;
  signed_by_name: string;
  signed_at_sec: number;
  supersedes_command_id: string | null;
  superseded_by_command_id: string | null;
  correction_note: string | null;
  started_at_sec: number | null;
  ended_at_sec: number | null;
  end_reason: string | null;
  end_reason_label: string | null;
  revoked_reason: string | null;
  consents: EmergencyConsent[];
  quorum: { need: number; start: number; stop: number };
  executability: { ok: boolean; reasons: string[] };
  elapsed_air_sec?: number;
  remaining_air_sec?: number;
}

export interface StationInterval {
  id: number;
  station_id: string;
  station_name: string;
  station_freq: string;
  command_id: string;
  start_sec: number;
  end_sec: number | null;
  end_reason: string | null;
  end_reason_label: string | null;
  corrected_by: string | null;
}

export interface EmergencyAction {
  id: number;
  command_id: string;
  type: string;
  at_sec: number;
  actors: string[];
}

export interface EmergencyState {
  now_sec: number;
  quorum: number;
  officers: EmergencyOfficer[];
  online_officer_count: number;
  stations: EmergencyStation[];
  notices: EmergencyNotice[];
  commands: EmergencyCommand[];
  intervals: StationInterval[];
  actions: EmergencyAction[];
  executing_command_id: string | null;
  interrupted_segment_id: string | null;
}

export interface AppState {
  program: Program;
  user: User;
  role_label: string;
  segments: Segment[];
  schedule: Segment[];
  current: Segment | null;
  next: Segment | null;
  interrupted: Segment | null;
  facts: Fact[];
  events: EventItem[];
  todos: Todo[];
  approvals: Approval[];
  recovery: Recovery;
  emergency: EmergencyState;
  elapsed_live_sec: number | null;
}
