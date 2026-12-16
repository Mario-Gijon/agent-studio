import { createContext, useContext } from "react";
import type {
  AgentCatalog,
  AppSettings,
  BackendHealth,
  CodexModel,
  CodexQuotas,
  CodexStatus,
  ExecutionState,
  Project,
  TestEnvironment,
} from "./api/types";

export type AppData = {
  health: BackendHealth | null;
  codex: CodexStatus | null;
  model: CodexModel | null;
  quotas: CodexQuotas | null;
  projects: Project[];
  executions: ExecutionState[];
  settings: AppSettings | null;
  agents: AgentCatalog | null;
  testEnvironment: TestEnvironment | null;
  loading: boolean;
  tokenReady: boolean;
  lastRefreshAt: string | null;
  refresh: () => Promise<void>;
  refreshQuota: () => Promise<void>;
  refreshExecutions: () => Promise<void>;
  navigate: (path: string) => void;
  notify: (message: string, tone?: "success" | "error" | "info") => void;
};

const AppStateContext = createContext<AppData | null>(null);

export const AppStateProvider = AppStateContext.Provider;

export function useAppState() {
  const value = useContext(AppStateContext);
  if (!value) throw new Error("AppStateProvider is missing");
  return value;
}
