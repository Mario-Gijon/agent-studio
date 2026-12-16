import type {
  AgentCatalog,
  AppSettings,
  BackendHealth,
  BudgetProposal,
  BudgetWindowConfig,
  CodexModel,
  CodexQuotas,
  CodexStatus,
  ExecutionEvent,
  ExecutionPolicy,
  ExecutionState,
  GitReview,
  PlanDetails,
  PlanSummary,
  Preparation,
  Project,
  ResultManifest,
  TestEnvironment,
} from "./api/types";

export * from "./api/types";

const apiBase = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://127.0.0.1:8000";

export class ApiRequestError extends Error {
  readonly status: number;
  readonly issues: unknown[];

  constructor(
    message: string,
    status: number,
    issues: unknown[] = [],
  ) {
    super(message);
    this.name = "ApiRequestError";
    this.status = status;
    this.issues = issues;
  }
}

class AgentStudioApi {
  private localToken: string | null = null;
  private tokenPromise: Promise<string> | null = null;

  async initialize(): Promise<string> {
    if (this.localToken) return this.localToken;
    if (!this.tokenPromise) {
      this.tokenPromise = this.requestToken().finally(() => {
        this.tokenPromise = null;
      });
    }
    this.localToken = await this.tokenPromise;
    return this.localToken;
  }

  async renewLocalToken(): Promise<string> {
    this.localToken = null;
    this.tokenPromise = null;
    return this.initialize();
  }

  private async requestToken(): Promise<string> {
    const response = await fetch(this.url("/api/v1/local-token"), {
      headers: { Accept: "application/json" },
      cache: "no-store",
      credentials: "omit",
    });
    if (!response.ok) throw new ApiRequestError("No se pudo habilitar la API local", response.status);
    const data = (await response.json()) as { token?: string };
    if (!data.token) throw new ApiRequestError("La API local no entregó autorización", response.status);
    return data.token;
  }

  private url(path: string): string {
    return new URL(path, apiBase.endsWith("/") ? apiBase : `${apiBase}/`).toString();
  }

  private async request<T>(path: string, init?: RequestInit, mutating = false): Promise<T> {
    const headers = new Headers(init?.headers);
    headers.set("Accept", "application/json");
    if (mutating) {
      headers.set("Content-Type", headers.get("Content-Type") ?? "application/json");
      headers.set("X-Agent-Studio-Token", await this.initialize());
    }
    const response = await fetch(this.url(path), {
      ...init,
      headers,
      credentials: "omit",
    });
    if (!response.ok) {
      let payload: { detail?: string | { message?: string; issues?: unknown[] } } = {};
      try {
        payload = (await response.json()) as typeof payload;
      } catch {
        // Keep transport failures generic; response bodies can contain private paths.
      }
      const detail = payload.detail;
      const message = typeof detail === "string" ? detail : detail?.message;
      const issues = typeof detail === "object" && Array.isArray(detail?.issues) ? detail.issues : [];
      throw new ApiRequestError(message ?? `La API rechazó la operación (${response.status})`, response.status, issues);
    }
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  get<T>(path: string): Promise<T> {
    return this.request<T>(path);
  }

  post<T>(path: string, body?: unknown): Promise<T> {
    return this.request<T>(
      path,
      { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) },
      true,
    );
  }

  patch<T>(path: string, body: unknown): Promise<T> {
    return this.request<T>(path, { method: "PATCH", body: JSON.stringify(body) }, true);
  }

  async download(path: string, body?: unknown): Promise<Blob> {
    const headers = new Headers({ Accept: "application/zip,application/octet-stream,text/plain" });
    let init: RequestInit = { method: "GET", headers, credentials: "omit" };
    if (body !== undefined) {
      headers.set("Content-Type", "application/json");
      headers.set("X-Agent-Studio-Token", await this.initialize());
      init = { ...init, method: "POST", body: JSON.stringify(body) };
    }
    const response = await fetch(this.url(path), init);
    if (!response.ok) {
      let detail = "No se pudo recuperar el resultado.";
      try {
        const payload = (await response.json()) as { detail?: string };
        if (typeof payload.detail === "string") detail = payload.detail;
      } catch { /* Keep binary error responses generic. */ }
      throw new ApiRequestError(detail, response.status);
    }
    return response.blob();
  }

  delete<T>(path: string): Promise<T> {
    return this.request<T>(path, { method: "DELETE" }, true);
  }

  uploadArchive(projectId: string, file: File): Promise<PlanSummary> {
    return this.request<PlanSummary>(
      `/api/v1/projects/${encodeURIComponent(projectId)}/plans/archive`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/zip",
          "X-Plan-Source-Name": file.name,
        },
        body: file,
      },
      true,
    );
  }

  async uploadFolder(projectId: string, files: FileList): Promise<PlanSummary> {
    const entries = await Promise.all(
      Array.from(files).map(async (file) => ({
        path: file.webkitRelativePath || file.name,
        content_base64: await fileAsBase64(file),
      })),
    );
    return this.post<PlanSummary>(`/api/v1/projects/${encodeURIComponent(projectId)}/plans/folder`, {
      source_name: files[0]?.webkitRelativePath.split("/")[0] ?? "Carpeta de plan",
      files: entries,
    });
  }

  streamUrl(executionId: string, afterSequence: number): string {
    const url = new URL(
      `/api/v1/executions/${encodeURIComponent(executionId)}/stream`,
      apiBase.endsWith("/") ? apiBase : `${apiBase}/`,
    );
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    url.searchParams.set("after_sequence", String(afterSequence));
    return url.toString();
  }

  async openExecutionStream(executionId: string, afterSequence: number): Promise<WebSocket> {
    const token = await this.initialize();
    return new WebSocket(this.streamUrl(executionId, afterSequence), [
      "agent-studio.v1",
      `agent-studio-token.${token}`,
    ]);
  }
}

async function fileAsBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const chunkSize = 3 * 8192;
  let encoded = "";
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    const chunk = bytes.subarray(offset, Math.min(offset + chunkSize, bytes.length));
    encoded += btoa(String.fromCharCode(...chunk));
  }
  return encoded;
}

export const api = new AgentStudioApi();

export const fetchBackendHealth = () => api.get<BackendHealth>("/health");
export const fetchCodexStatus = () => api.get<CodexStatus>("/api/v1/codex/status");
export const fetchCodexModel = () => api.get<CodexModel>("/api/v1/codex/models");
export const fetchCodexQuotas = () => api.get<CodexQuotas>("/api/v1/quotas/status");
export const fetchProjects = () => api.get<{ projects: Project[] }>("/api/v1/projects");
export const fetchExecutions = () => api.get<{ executions: ExecutionState[] }>("/api/v1/executions");
export const fetchAgentCatalog = () => api.get<AgentCatalog>("/api/v1/agents/catalog");
export const fetchAgentInstructions = (role: string) => api.get<{ resource_id: string; content: string }>(`/api/v1/agents/catalog/roles/${encodeURIComponent(role)}/instructions`);
export const fetchAgentSkill = (skill: string) => api.get<{ resource_id: string; content: string; sha256: string }>(`/api/v1/agents/catalog/skills/${encodeURIComponent(skill)}`);
export const fetchSettings = () => api.get<AppSettings>("/api/v1/settings");
export const fetchTestEnvironment = () => api.get<TestEnvironment>("/api/v1/test/environment");
export const fetchProjectReview = (id: string) => api.get<GitReview>(`/api/v1/projects/${encodeURIComponent(id)}`);
export const fetchPlans = (id: string) => api.get<{ plans: PlanSummary[] }>(`/api/v1/projects/${encodeURIComponent(id)}/plans`);
export const fetchPlanDetails = (projectId: string, snapshotId: string) =>
  api.get<PlanDetails>(`/api/v1/projects/${encodeURIComponent(projectId)}/plans/${encodeURIComponent(snapshotId)}`);
export const fetchPreparation = (id: string) => api.get<Preparation>(`/api/v1/preparations/${encodeURIComponent(id)}`);
export const fetchExecution = (id: string) => api.get<ExecutionState>(`/api/v1/executions/${encodeURIComponent(id)}`);
export const fetchResultManifest = (id: string) => api.get<ResultManifest>(`/api/v1/executions/${encodeURIComponent(id)}/results/preview`);
export const fetchResultReport = (id: string, name: string) => api.download(`/api/v1/executions/${encodeURIComponent(id)}/results/report/${encodeURIComponent(name)}`);
export const fetchResultArtifact = (id: string, path: string) => api.download(`/api/v1/executions/${encodeURIComponent(id)}/results/files/${path.split("/").map(encodeURIComponent).join("/")}`);
export const uploadExecutionEvidence = async (id: string, milestoneId: string, file: File) => api.post<Record<string, unknown>>(`/api/v1/executions/${encodeURIComponent(id)}/results/evidence`, {
  milestone_id: milestoneId,
  filename: file.name,
  content_base64: await fileAsBase64(file),
  evidence_type: file.type.startsWith("image/") ? "screenshot" : file.name.endsWith(".json") ? "browser_report" : "other",
});
export const exportExecutionResults = (id: string, preview: ResultManifest) => api.download(`/api/v1/executions/${encodeURIComponent(id)}/results/export`, {
  revision: preview.revision,
  generated_at: preview.generated_at,
  manifest_sha256: preview.manifest_sha256,
});
export const fetchExecutionEvents = (id: string, after = 0) =>
  api.get<{ events: ExecutionEvent[]; last_sequence: number; reconcile_required: boolean; state?: ExecutionState | null }>(
    `/api/v1/executions/${encodeURIComponent(id)}/events?after_sequence=${after}`,
  );
export const fetchBudget = (id: string) => api.get<Record<string, unknown>>(`/api/v1/budgets/${encodeURIComponent(id)}`);
export const openExecutionStream = (id: string, sequence: number) => api.openExecutionStream(id, sequence);

export function proposeBudget(body: {
  execution_id: string;
  project_id: string;
  plan_hash: string;
  five_hours: BudgetWindowConfig;
  weekly: BudgetWindowConfig;
}): Promise<BudgetProposal> {
  return api.post("/api/v1/budgets/proposals", body);
}

export function authorizeBudget(executionId: string, proposal: BudgetProposal) {
  return api.post<Record<string, unknown>>(`/api/v1/budgets/${encodeURIComponent(executionId)}/authorize`, {
    proposal_id: proposal.proposal_id,
    digest: proposal.digest,
  });
}

export function proposePreparation(projectId: string, body: {
  snapshot_id: string;
  base_ref: string;
  target_branch: string;
  branch_mode: "new" | "continue";
  remote: string | null;
}) {
  return api.post<Preparation>(`/api/v1/projects/${encodeURIComponent(projectId)}/preparations`, body);
}

export function proposeExecution(body: {
  execution_id: string;
  project_id: string;
  snapshot_id: string;
  preparation_id: string;
  policy: ExecutionPolicy;
}) {
  return api.post<ExecutionState>("/api/v1/executions/proposals", body);
}

export const authorizePreparation = (id: string, digest: string) =>
  api.post<Record<string, unknown>>(`/api/v1/preparations/${encodeURIComponent(id)}/authorize`, { authorization_digest: digest });
export const createPreparationWorktree = (id: string) =>
  api.post<Record<string, unknown>>(`/api/v1/preparations/${encodeURIComponent(id)}/worktree`);
export const authorizeExecution = (id: string, digest: string) =>
  api.post<ExecutionState>(`/api/v1/executions/${encodeURIComponent(id)}/authorize`, { digest });
export const pauseExecution = (id: string) =>
  api.post<ExecutionState>(`/api/v1/executions/${encodeURIComponent(id)}/pause`, { reason: "manual_pause" });
export const cancelExecution = (id: string) =>
  api.post<ExecutionState>(`/api/v1/executions/${encodeURIComponent(id)}/cancel`, { reason: "user_cancelled" });
export const resumeExecution = (id: string) => api.post<ExecutionState>(`/api/v1/executions/${encodeURIComponent(id)}/resume`);
export const reconcileExecution = (id: string) => api.post<ExecutionState>(`/api/v1/executions/${encodeURIComponent(id)}/reconcile`);
export const reauthorizeExecutionBudget = (id: string) =>
  api.post<Record<string, unknown>>(`/api/v1/executions/${encodeURIComponent(id)}/budget-reauthorize`);
export const simulateExecutionInTestEnvironment = (id: string) =>
  api.post<ExecutionState>(`/api/v1/test/executions/${encodeURIComponent(id)}/simulate`);
