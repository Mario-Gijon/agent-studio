import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  Bot,
  CheckCircle2,
  CircleDot,
  Clock3,
  FolderPlus,
  GitBranch,
  Layers3,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import { fetchBudget, fetchCodexQuotas, fetchExecutionEvents } from "../api";
import type { CodexQuotas, ExecutionEvent, ExecutionState } from "../api/types";
import { useAppState } from "../AppState";
import { formatDate, roleLabels, shortSha, statusLabels, statusTone } from "../lib/format";
import { Badge, Button, Card, EmptyState, SectionHeader } from "../components/ui";
import { QuotaCards } from "../components/QuotaCards";

const activeStatuses = new Set([
  "RUNNING",
  "STOPPING",
  "PUBLICATION_PENDING",
  "INTERRUPTION_UNCONFIRMED",
  "RECOVERY_REQUIRED",
]);

export function HomeView() {
  const app = useAppState();
  const refreshQuota = app.refreshQuota;
  const refreshExecutions = app.refreshExecutions;
  const hasActiveExecution = app.executions.some((item) => activeStatuses.has(item.state));
  useEffect(() => {
    void refreshQuota();
    const timer = window.setInterval(() => {
      void refreshQuota();
      if (hasActiveExecution) void refreshExecutions();
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [hasActiveExecution, refreshExecutions, refreshQuota]);
  const activeExecution = useMemo(
    () => app.executions.find((item) => activeStatuses.has(item.state)) ?? null,
    [app.executions],
  );
  return (
    <div className="view-stack">
      <SectionHeader
        eyebrow="VISTA GENERAL"
        title="Inicio"
        description="Conexión, cuota y estado de los proyectos que supervisas."
        action={(
          <Button onClick={() => void app.refresh()} aria-label="Actualizar estado">
            <RefreshCw size={15} /> Actualizar
          </Button>
        )}
      />

      <section className="service-row" aria-label="Estado de servicios">
        <ServiceState
          label="Backend local"
          value={app.health?.status === "ok" ? "Disponible" : app.health ? "No disponible" : "Sin respuesta"}
          healthy={app.health?.status === "ok"}
          detail="API en loopback"
        />
        <ServiceState
          label="Codex App Server"
          value={app.codex?.connected ? "Conectado" : "Desconectado"}
          healthy={Boolean(app.codex?.connected)}
          detail={app.codex?.cli_version ? `Codex CLI ${app.codex.cli_version}` : `Protocolo ${app.codex?.protocol_version ?? "—"}`}
        />
        <ServiceState
          label="Autenticación"
          value={app.codex?.authentication.state === "authenticated" ? "ChatGPT activo" : authLabel(app.codex?.authentication.state)}
          healthy={app.codex?.authentication.state === "authenticated"}
          detail={app.codex?.authentication.plan ? `Plan ${app.codex.authentication.plan}` : "No se muestra información privada"}
        />
        <ServiceState
          label="GPT-6 Luna"
          value={app.model?.available ? "Disponible" : "No confirmado"}
          healthy={Boolean(app.model?.available)}
          detail={app.model?.available ? app.model.supported_reasoning_efforts.join(" · ") : "Sin inferencia durante esta consulta"}
        />
      </section>

      <div className="home-section-heading">
        <div><p className="eyebrow">CUOTA DE CUENTA</p><h2>Disponibilidad observada</h2></div>
        <p>Consumo compartido con otras sesiones, no atribuible a cada rol.</p>
      </div>
      <QuotaCards quotas={app.quotas} synthetic={Boolean(app.testEnvironment)} />

      <div className="home-section-heading home-section-heading-space">
        <div><p className="eyebrow">SUPERVISIÓN</p><h2>Ejecución</h2></div>
        {activeExecution && <Badge tone={statusTone(activeExecution.state)}>{statusLabels[activeExecution.state] ?? activeExecution.state}</Badge>}
      </div>
      {activeExecution ? (
        <ActiveExecutionCard execution={activeExecution} />
      ) : (
        <EmptyState
          icon={<Layers3 size={20} />}
          title="No hay ejecuciones activas"
          message="Prepara un proyecto para revisar sus permisos, cuota y política de publicación. La ejecución live permanece deshabilitada."
          action={(
            <div className="empty-actions">
              <Button variant="primary" onClick={() => app.navigate("#/nueva")}><Sparkles size={15} /> Nueva ejecución</Button>
              <Button onClick={() => app.navigate("#/proyectos")}><FolderPlus size={15} /> Añadir proyecto</Button>
            </div>
          )}
        />
      )}

      <div className="home-bottom-grid">
        <Card className="recent-projects-card">
          <div className="card-heading-row">
            <div><p className="eyebrow">REPOSITORIOS</p><h2>Proyectos recientes</h2></div>
            <Button variant="ghost" size="small" onClick={() => app.navigate("#/proyectos")}>Ver proyectos <ArrowUpRight size={14} /></Button>
          </div>
          {app.projects.length ? (
            <div className="recent-project-list">
              {app.projects.slice(0, 4).map((project) => (
                <button className="recent-project" key={project.id} onClick={() => app.navigate(`#/proyectos?project=${encodeURIComponent(project.id)}`)}>
                  <span className="project-mark"><GitBranch size={16} /></span>
                  <span className="recent-project-main"><strong>{project.name}</strong><small>{project.checkout_root}</small></span>
                  <ArrowUpRight size={14} aria-hidden="true" />
                </button>
              ))}
            </div>
          ) : (
            <div className="compact-empty"><span>Aún no hay proyectos registrados.</span><button type="button" onClick={() => app.navigate("#/proyectos")}>Registrar repositorio</button></div>
          )}
        </Card>

        <Card className="safety-card">
          <div className="safety-title"><ShieldAlert size={17} /><strong>Controles activos</strong></div>
          <ul>
            <li><CheckCircle2 size={14} /> Inicio live bloqueado</li>
            <li><CheckCircle2 size={14} /> App Server no expuesto al navegador</li>
            <li><CheckCircle2 size={14} /> Publicación requiere autorización</li>
          </ul>
          <div className="last-updated"><Clock3 size={13} /> Estado consultado {app.lastRefreshAt ? formatDate(app.lastRefreshAt) : "—"}</div>
        </Card>
      </div>
    </div>
  );
}

function ServiceState({ label, value, healthy, detail }: { label: string; value: string; healthy: boolean; detail: string }) {
  return (
    <Card className="service-card">
      <div className="service-card-heading"><span className={`service-icon ${healthy ? "service-good" : "service-muted"}`}><CircleDot size={15} /></span><span>{label}</span></div>
      <strong>{value}</strong>
      <small>{detail}</small>
    </Card>
  );
}

function ActiveExecutionCard({ execution }: { execution: ExecutionState }) {
  const app = useAppState();
  const [events, setEvents] = useState<ExecutionEvent[]>([]);
  const [budget, setBudget] = useState<Record<string, unknown> | null>(null);
  const [quotaObservation, setQuotaObservation] = useState<CodexQuotas | null>(null);
  const project = app.projects.find((item) => item.id === execution.project_id);
  const completed = execution.completed_milestones.length;
  const total = execution.milestone_order.length;
  const currentTitle = execution.current_milestone
    ? String(execution.milestones[execution.current_milestone]?.title ?? execution.current_milestone)
    : "Sin hito activo";

  useEffect(() => {
    let active = true;
    const refreshObservedSummary = async () => {
      const [eventsResult, budgetResult, quotaResult] = await Promise.allSettled([
        fetchExecutionEvents(execution.execution_id),
        fetchBudget(execution.execution_id),
        fetchCodexQuotas(),
      ]);
      if (!active) return;
      if (eventsResult.status === "fulfilled") setEvents(eventsResult.value.events.slice(-4).reverse());
      if (budgetResult.status === "fulfilled") setBudget(budgetResult.value);
      if (quotaResult.status === "fulfilled") setQuotaObservation(quotaResult.value);
    };
    void refreshObservedSummary();
    const timer = window.setInterval(() => void refreshObservedSummary(), 30_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [execution.execution_id]);

  const roles = ["orchestrator", "implementer", "validator"].map((role) => {
    const turn = execution.role_turns.filter((item) => item.role === role && item.milestone_id === execution.current_milestone).at(-1);
    const effort = execution.effort_ledger[execution.current_milestone ?? ""]?.[role];
    return { role, status: homeRoleStatus(String(turn?.status ?? ""), execution.state), task: String(turn?.task_id ?? ""), effort: String(effort?.current ?? "—") };
  });
  const budgetWindowProgress = budget?.window_progress as Record<string, { cumulative_account_increment_points?: number }> | undefined;
  return (
    <Card className="active-execution-card">
      <div className="active-execution-top">
        <div className="active-run-icon"><Activity size={18} /></div>
        <div className="active-run-identity">
          <div className="active-run-title"><strong>{String(execution.plan.implementation_id)}</strong><Badge tone={statusTone(execution.state)}>{statusLabels[execution.state] ?? execution.state}</Badge></div>
          <span>{project?.name ?? execution.project_id} <span className="dot-separator">·</span> {project?.checkout_root ?? "Proyecto registrado"}</span>
        </div>
        <Button size="small" onClick={() => app.navigate(`#/ejecucion/${encodeURIComponent(execution.execution_id)}`)}>Ver detalle <ArrowUpRight size={14} /></Button>
      </div>
      <div className="active-run-meta">
        <span><GitBranch size={14} /> {execution.branch}</span>
        <span><Layers3 size={14} /> {currentTitle}</span>
        <span className="mono">SHA {shortSha(execution.last_validated_sha)}</span>
      </div>
      <div className="milestone-progress-row">
        <strong>Hitos</strong>
        <span>{completed} de {total} completados</span>
        <div className="milestone-progress"><span style={{ width: `${total ? completed / total * 100 : 0}%` }} /></div>
      </div>
      <div className="active-run-lower">
        <div className="active-roles">
          <p className="mini-label">ESTADO OBSERVABLE DE LOS ROLES</p>
          {roles.map((item) => <div className="active-role-row" key={item.role}><Bot size={14} /><strong>{roleLabels[item.role] ?? item.role}</strong><span>{item.status}</span><small>{item.effort} solicitado{item.task ? ` · ${item.task}` : ""}; efectivo desconocido</small></div>)}
        </div>
        <div className="observed-budget">
          <p className="mini-label">PRESUPUESTO OBSERVADO</p>
          {budgetWindowProgress ? Object.entries(budgetWindowProgress).slice(0, 2).map(([key, value]) => (
            <div className="budget-line" key={key}><span>{key === "five_hours" ? "5 horas" : "Semanal"}</span><strong>{value.cumulative_account_increment_points == null ? "Sin observación" : `${value.cumulative_account_increment_points.toFixed(1)} pp`}</strong><small>{quotaObservation?.freshness?.state === "fresh" ? `${quotaObservation.windows[key as "five_hours" | "weekly"]?.remaining_percent ?? "—"}% restante` : "observación obsoleta o ausente"}</small></div>
          )) : <span className="subtle-copy">Sin balance observado disponible.</span>}
        </div>
      </div>
      <div className="active-last-event">
        <div><Clock3 size={13} /><span>Último evento</span></div>
        {events[0] ? <><strong>{eventLabel(events[0].event)}</strong><small>{formatDate(events[0].timestamp)}</small></> : <span className="subtle-copy">Todavía no hay eventos persistidos.</span>}
      </div>
    </Card>
  );
}

function eventLabel(event: string) {
  return event.replaceAll(".", " · ").replaceAll("_", " ");
}

function authLabel(state: string | undefined) {
  if (state === "authenticated") return "Autenticado";
  if (state === "unauthenticated") return "Sin autenticar";
  if (state === "unavailable") return "No disponible";
  if (state === "unknown") return "No confirmado";
  return "Sin lectura";
}

function homeRoleStatus(status: string, executionState: string) {
  if (status === "start_pending") return "Preparando sesión";
  if (status === "inProgress") return "Trabajando";
  if (status === "completed") return "Completado";
  if (status === "failed" || status === "declined") return "Bloqueado";
  if (["interrupted", "cancelled"].includes(status)) return "Interrumpido";
  if (executionState === "STOPPING") return "Interrumpiendo";
  if (["PAUSED", "INTERRUPTION_UNCONFIRMED", "RECOVERY_REQUIRED"].includes(executionState)) return "Interrumpido";
  if (["BLOCKED", "FAILED"].includes(executionState)) return "Bloqueado";
  return status ? "Estado desconocido" : "Pendiente";
}
