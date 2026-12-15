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
  ordinary_usage_allowed: boolean | null;
  windows: { five_hours: QuotaWindow | null; weekly: QuotaWindow | null };
  sampled_at: string;
  reason: string | null;
};

const apiBase = import.meta.env.VITE_API_BASE_URL ?? "";

async function get<T>(path: string): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error(response.status === 503 ? "Backend o Codex no disponible" : `Error HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

export const fetchBackendHealth = () => get<BackendHealth>("/health");
export const fetchCodexStatus = () => get<CodexStatus>("/api/v1/codex/status");
export const fetchCodexModel = () => get<CodexModel>("/api/v1/codex/models");
export const fetchCodexQuotas = () => get<CodexQuotas>("/api/v1/codex/quotas");
