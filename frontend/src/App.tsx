import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  fetchAgentCatalog,
  fetchBackendHealth,
  fetchCodexModel,
  fetchCodexQuotas,
  fetchCodexStatus,
  fetchExecutions,
  fetchProjects,
  fetchSettings,
  fetchTestEnvironment,
} from "./api";
import type { AppData } from "./AppState";
import { AppStateProvider } from "./AppState";
import { AppShell } from "./components/AppShell";
import { Loading } from "./components/ui";
import { HomeView } from "./views/HomeView";
import { ProjectsView } from "./views/ProjectsView";
import { NewExecutionView } from "./views/NewExecutionView";
import { ExecutionDetailView } from "./views/ExecutionDetailView";
import { HistoryView } from "./views/HistoryView";
import { SettingsView } from "./views/SettingsView";
import type { AgentCatalog, AppSettings, BackendHealth, CodexModel, CodexQuotas, CodexStatus, ExecutionState, Project, TestEnvironment } from "./api/types";
import "./App.css";

type Toast = { message: string; tone: "success" | "error" | "info" } | null;

function currentPath() {
  return window.location.hash || "#/inicio";
}

function App() {
  const [path, setPath] = useState(currentPath);
  const [loading, setLoading] = useState(true);
  const [tokenReady, setTokenReady] = useState(false);
  const [health, setHealth] = useState<BackendHealth | null>(null);
  const [codex, setCodex] = useState<CodexStatus | null>(null);
  const [model, setModel] = useState<CodexModel | null>(null);
  const [quotas, setQuotas] = useState<CodexQuotas | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [executions, setExecutions] = useState<ExecutionState[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [agents, setAgents] = useState<AgentCatalog | null>(null);
  const [testEnvironment, setTestEnvironment] = useState<TestEnvironment | null>(null);
  const [lastRefreshAt, setLastRefreshAt] = useState<string | null>(null);
  const [toast, setToast] = useState<Toast>(null);

  const navigate = useCallback((destination: string) => {
    const hash = destination.startsWith("#") ? destination : `#${destination.startsWith("/") ? "" : "/"}${destination}`;
    if (window.location.hash === hash) setPath(hash);
    else window.location.hash = hash;
  }, []);

  const notify = useCallback((message: string, tone: "success" | "error" | "info" = "info") => {
    setToast({ message, tone });
    window.setTimeout(() => setToast((current) => current?.message === message ? null : current), 5200);
  }, []);

  const refresh = useCallback(async () => {
    const token = await api.initialize().then(() => true).catch(() => false);
    setTokenReady(token);
    const settled = await Promise.allSettled([
      fetchBackendHealth(),
      fetchCodexStatus(),
      fetchCodexModel(),
      fetchCodexQuotas(),
      fetchProjects(),
      fetchExecutions(),
      fetchSettings(),
      fetchAgentCatalog(),
      fetchTestEnvironment(),
    ]);
    const value = <T,>(index: number): T | null => {
      const result = settled[index];
      return result?.status === "fulfilled" ? result.value as T : null;
    };
    setHealth(value<BackendHealth>(0));
    setCodex(value<CodexStatus>(1));
    setModel(value<CodexModel>(2));
    setQuotas(value<CodexQuotas>(3));
    const projectResult = value<{ projects: Project[] }>(4);
    if (projectResult) setProjects(projectResult.projects);
    const executionResult = value<{ executions: ExecutionState[] }>(5);
    if (executionResult) setExecutions(executionResult.executions);
    setSettings(value<AppSettings>(6));
    setAgents(value<AgentCatalog>(7));
    setTestEnvironment(value<TestEnvironment>(8));
    setLastRefreshAt(new Date().toISOString());
    setLoading(false);
  }, []);

  const refreshQuota = useCallback(async () => {
    try { setQuotas(await fetchCodexQuotas()); } catch { /* Keep last sample and its backend freshness metadata. */ }
  }, []);

  const refreshExecutions = useCallback(async () => {
    try { setExecutions((await fetchExecutions()).executions); } catch { /* Preserve persisted snapshot already on screen. */ }
  }, []);

  useEffect(() => {
    const updatePath = () => setPath(currentPath());
    window.addEventListener("hashchange", updatePath);
    if (!window.location.hash) window.location.hash = "#/inicio";
    void refresh();
    return () => window.removeEventListener("hashchange", updatePath);
  }, [refresh]);

  const state = useMemo<AppData>(() => ({
    health,
    codex,
    model,
    quotas,
    projects,
    executions,
    settings,
    agents,
    testEnvironment,
    loading,
    tokenReady,
    lastRefreshAt,
    refresh,
    refreshQuota,
    refreshExecutions,
    navigate,
    notify,
  }), [
    health,
    codex,
    model,
    quotas,
    projects,
    executions,
    settings,
    agents,
    testEnvironment,
    loading,
    tokenReady,
    lastRefreshAt,
    refresh,
    refreshQuota,
    refreshExecutions,
    navigate,
    notify,
  ]);

  const view = useMemo(() => {
    if (path.startsWith("#/nueva")) {
      const query = path.split("?", 2)[1] ?? "";
      const projectId = new URLSearchParams(query).get("project") ?? undefined;
      return <NewExecutionView projectId={projectId} />;
    }
    if (path.startsWith("#/ejecucion/")) {
      const executionId = decodeURIComponent(path.slice("#/ejecucion/".length));
      return <ExecutionDetailView key={executionId} executionId={executionId} />;
    }
    if (path.startsWith("#/proyectos")) return <ProjectsView />;
    if (path.startsWith("#/historial")) return <HistoryView />;
    if (path.startsWith("#/ajustes")) return <SettingsView />;
    return <HomeView />;
  }, [path]);

  return (
    <AppStateProvider value={state}>
      <AppShell state={state} path={path} toast={toast} onDismissToast={() => setToast(null)}>
        {loading ? <Loading label="Conectando con Agent Studio" /> : view}
      </AppShell>
    </AppStateProvider>
  );
}

export default App;
