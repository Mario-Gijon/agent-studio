export type LoadState<T> =
  | { state: "loading" }
  | { state: "ready"; value: T }
  | { state: "error"; message: string };

export type BackendHealth = { status: string; service: string };

export type CodexStatus = {
  connected: boolean;
  state: string;
  protocol_version: string;
  cli_version: string | null;
  server_version: string | null;
  message?: string;
  authentication: {
    state: "authenticated" | "unauthenticated" | "unknown" | "unavailable";
    provider: string | null;
    plan: string | null;
  };
};

export type CodexModel =
  | { available: false; model: string; reason: string | null }
  | {
      available: true;
      model: string;
      display_name: string | null;
      is_catalog_default: boolean;
      supported_reasoning_efforts: string[];
      standard_tier_requested: string;
      multi_agent_version: string | null;
      reason: null;
    };

export type QuotaWindow = {
  used_percent: number;
  remaining_percent: number;
  window_duration_minutes: number;
  resets_at: string | null;
};

export type CodexQuotas = {
  available: boolean;
  bucket: string;
  consumption_scope?: string;
  consumption_description?: string;
  ordinary_usage_allowed: boolean | null;
  windows: { five_hours: QuotaWindow | null; weekly: QuotaWindow | null };
  sampled_at: string | null;
  source?: string | null;
  freshness?: {
    state: "fresh" | "stale";
    age_seconds: number | null;
    maximum_age_seconds: number;
    event_continuity_valid: boolean;
    window_age_seconds: Record<string, number | null>;
    ordinary_usage_age_seconds: number | null;
    resets_valid: boolean;
  };
  connected?: boolean;
  reason: string | null;
};

export type Project = {
  id: string;
  name: string;
  description: string;
  checkout_root: string;
  git_dir: string;
  common_git_dir: string;
  linked_worktree: boolean;
  created_at: string;
  updated_at: string;
  retired_at: string | null;
};

export type GitChange = {
  path: string;
  index_status: string;
  worktree_status: string;
  status: string;
};

export type GitReview = {
  project?: Project;
  git: {
    checkout_root: string;
    git_dir: string;
    common_git_dir: string;
    linked_worktree: boolean;
    current_branch: string | null;
    head_sha: string;
    local_branches: string[];
    remote_tracking_branches: string[];
    remotes: Array<{
      name: string;
      urls: string[];
      push_urls: string[];
      push_compatible: boolean;
      configuration_sha256: string;
    }>;
    working_tree: { clean: boolean; changes: GitChange[] };
    worktrees: Array<{
      path: string;
      head_sha: string | null;
      branch: string | null;
      bare: boolean;
      detached: boolean;
      locked: boolean;
    }>;
  };
  diff?: { unstaged: { text: string }; staged: { text: string } };
};

export type PlanSummary = {
  id: string;
  project_id: string;
  plan_hash: string;
  schema_version: string;
  source_name: string;
  summary: {
    implementation_id: string;
    title: string;
    milestone_count: number;
    milestone_ids: string[];
  };
  imported_at: string;
};

export type PlanDetails = {
  snapshot: PlanSummary;
  manifest: {
    schema_version: string;
    project: { name: string };
    implementation: { id: string; title: string; description?: string };
    git: {
      base_branch?: string;
      target_branch?: string;
      commit_per_milestone?: boolean;
      auto_push?: boolean;
    };
    defaults: {
      model: string;
      reasoning: Record<string, { initial: string; max: string }>;
      max_correction_cycles?: number;
    };
    milestones: Array<{
      id: string;
      title: string;
      specification: string;
      depends_on: string[];
      reasoning?: Record<string, { initial: string; max: string }>;
      validation?: {
        commands?: Array<{
          id: string;
          cwd: string;
          command: string;
          required: boolean;
          timeout_seconds: number;
        }>;
      };
      evidence?: Record<string, unknown>;
      references?: Array<{ path: string; purpose: string }>;
    }>;
  };
  topological_order: string[];
};

export type Preparation = {
  preparation_id: string;
  project_id: string;
  state: string;
  base_ref: string;
  base_sha: string;
  target_branch: string;
  branch_mode: string;
  remote: string | null;
  worktree_path: string;
  plan_hash: string;
  model: string;
  reasoning: Record<string, { initial: string; max: string }>;
  permissions: Record<string, string>;
  authorization_digest: string;
  plan_snapshot_id: string;
  plan_schema_version: string;
  validation_commands: Array<{
    id: string;
    cwd: string;
    command: string;
    required: boolean;
    timeout_seconds: number;
  }>;
  auto_push_proposed?: boolean;
  effective_auto_push?: boolean;
  effective_auto_merge?: boolean;
};

export type BudgetWindowConfig = {
  mode: "additional" | "all";
  limit_points: number | null;
  margin_points: number;
  minimum_remaining_points: number | null;
};

export type BudgetProposal = {
  proposal_id: string;
  execution_id: string;
  project_id: string;
  plan_hash: string;
  created_at: string;
  quota_snapshot_at: string;
  windows: Record<"five_hours" | "weekly", {
    baseline_used_percent: number;
    authorized_points: number;
    margin_points: number;
    stop_increment_points: number;
    minimum_remaining_points: number | null;
    baseline_resets_at: string;
  }>;
  digest: string;
};

export type ExecutionPolicy = {
  milestones: Record<string, {
    implementer_paths: string[];
    deliverables: string[];
    validator_evidence_paths: string[];
  }>;
  approved_command_ids: Record<string, string[]>;
  role_permissions: Record<string, Record<string, {
    approval_policy: "never";
    sandbox: "read-only" | "workspace-write" | "danger-full-access";
    network_access: boolean;
    additional_roots: string[];
    explicit_full_access_authorization: boolean;
    explicit_network_authorization: boolean;
    explicit_roots_authorization: boolean;
  }>>;
  allow_checkpoint_commits: boolean;
  allow_publish: boolean;
  max_correction_cycles: number;
};

export type ExecutionState = {
  execution_id: string;
  state: string;
  mode: string;
  project_id: string;
  plan: {
    snapshot_id: string;
    plan_hash: string;
    schema_version: string;
    implementation_id: string;
    bindings: Record<string, unknown>;
  };
  preparation_id: string;
  branch: string;
  base_sha: string;
  worktree_path: string;
  remote: string | null;
  authorization: { digest: string; authorized_at: string | null; policy: ExecutionPolicy };
  role_profiles: Record<string, Record<string, Record<string, unknown>>>;
  effort_ledger: Record<string, Record<string, Record<string, unknown>>>;
  milestone_order: string[];
  milestones: Record<string, Record<string, unknown>>;
  completed_milestones: string[];
  current_milestone: string | null;
  current_task: string | null;
  tasks: Array<Record<string, unknown>>;
  sessions: Array<Record<string, unknown>>;
  role_turns: Array<Record<string, unknown>>;
  attempts: Array<Record<string, unknown>>;
  checks: Array<Record<string, unknown>>;
  findings: Array<Record<string, unknown>>;
  checkpoints: Array<Record<string, unknown>>;
  git_intents: Array<Record<string, unknown>>;
  last_validated_sha: string;
  publication: Record<string, unknown>;
  budget_close: Record<string, unknown>;
  continuity: Array<Record<string, unknown>>;
  recovery_classification?: Record<string, unknown> | null;
  stop_reason: string | null;
  created_at: string;
  updated_at: string;
};

export type ResultManifest = {
  revision: number;
  generated_at: string;
  manifest_sha256: string;
  file_count: number;
  total_size: number;
  files: Array<{ path: string; size: number; sha256: string; kind: string }>;
  summary_preview: string;
  complete: boolean;
  state: string;
  evidence_items: Array<{
    execution_id: string;
    milestone_id: string;
    task_id?: string | null;
    attempt?: number | null;
    role: string;
    type: string;
    path: string;
    display_name?: string;
    created_at: string;
    tree_sha?: string | null;
    result?: string | null;
    source: string;
    size: number;
    sha256: string;
    freshness: string;
    execution_state?: string;
    captured_execution_state?: string;
    current_execution_state?: string;
    tree_relationship?: string;
    tree_sha_current?: string | null;
    tree_matches_current?: boolean;
  }>;
};

export type ExecutionEvent = {
  schema_version: number;
  sequence: number;
  timestamp: string;
  execution_id: string;
  event: string;
  state: string;
  details: Record<string, unknown>;
};

export type AgentCatalog = {
  schema_version: string;
  model: string;
  service_tier: string;
  supported_efforts: string[];
  roles: Record<string, {
    approval_policy: string;
    default_sandbox: string;
    allowed_skills: string[];
  }>;
  skills: string[];
  permission_limitations: string[];
  hooks: { policy: string; installed_by_agent_studio: boolean; detail: string };
};

export type AppSettings = {
  schema_version: number;
  worktree_root: string;
  protected_branches: string[];
  notifications_enabled: boolean;
  config_directory: string;
  data_directory: string;
  codex_config_directory: string;
};

export type TestEnvironment = {
  isolated: true;
  kind: "simulated_app_server";
  quota_data: "synthetic";
  fixture_repo_path: string;
  fixture_remote_path: string;
  fixture_plan_archive: string;
};

export type BudgetWindowRequest = {
  mode: "additional" | "all";
  limit_points: number | null;
  margin_points: number;
  minimum_remaining_points: number | null;
};

export type RolePermission = {
  approval_policy: "never";
  sandbox: "read-only" | "workspace-write" | "danger-full-access";
  network_access: boolean;
  additional_roots: string[];
  explicit_full_access_authorization: boolean;
  explicit_network_authorization: boolean;
  explicit_roots_authorization: boolean;
};
