import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  CircleStop,
  GitBranch,
  Pause,
  Play,
  RefreshCw,
  Sparkles,
} from "lucide-react";
import {
  api,
  authorizeBudget,
  fetchBudget,
  fetchExecution,
  fetchExecutionEvents,
  openExecutionStream,
  pauseExecution,
  reconcileExecution,
  reauthorizeExecutionBudget,
  resumeExecution,
  simulateExecutionInTestEnvironment,
} from "../api";
import type { BudgetWindowConfig, ExecutionEvent, ExecutionState } from "../api/types";
import { useAppState } from "../AppState";
import { formatDate, roleLabels, shortSha, statusLabels, statusTone } from "../lib/format";
import { Badge, Button, Card, Field, Loading, Modal, Notice, SectionHeader } from "../components/ui";

type StreamState = "connecting" | "connected" | "reconnecting" | "disconnected";

export function ExecutionDetailView({ executionId }: { executionId: string }) {
  const app = useAppState();
  const [execution, setExecution] = useState<ExecutionState | null>(null);
  const [events, setEvents] = useState<ExecutionEvent[]>([]);
  const [budget, setBudget] = useState<Record<string, unknown> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [stream, setStream] = useState<StreamState>("connecting");
  const [busyAction, setBusyAction] = useState("");
  const [simulating, setSimulating] = useState(false);
  const [budgetModal, setBudgetModal] = useState(false);
  const [budgetRunning, setBudgetRunning] = useState(false);
  const [budgetForm, setBudgetForm] = useState({ fiveHours: "10", weekly: "15", margin: "3", minimum: "5" });
  const cursorRef = useRef(0);
  const eventIdsRef = useRef(new Set<number>());
  const project = app.projects.find((item) => item.id === execution?.project_id);
  const active = Boolean(execution && ["RUNNING", "STOPPING", "INTERRUPTION_UNCONFIRMED", "PUBLICATION_PENDING"].includes(execution.state));

  const loadSnapshot = useCallback(async () => {
    const [state, eventPage, budgetState] = await Promise.all([
      fetchExecution(executionId),
      fetchExecutionEvents(executionId, 0),
      fetchBudget(executionId).catch(() => null),
    ]);
    setExecution((current) => current && Date.parse(current.updated_at) > Date.parse(state.updated_at) ? current : state);
    setBudget(budgetState);
    setEvents(eventPage.events);
    eventIdsRef.current = new Set(eventPage.events.map((item) => item.sequence));
    cursorRef.current = eventPage.last_sequence;
    return eventPage.last_sequence;
  }, [executionId]);

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let retryTimer: number | null = null;
    let attempt = 0;
    let reconciling = false;
    let connecting = false;

    const applyEvent = (event: ExecutionEvent) => {
      if (event.sequence <= cursorRef.current || eventIdsRef.current.has(event.sequence)) return;
      if (event.sequence !== cursorRef.current + 1 && cursorRef.current !== 0) {
        void reconcileFromServer();
        return;
      }
      cursorRef.current = event.sequence;
      eventIdsRef.current.add(event.sequence);
      setEvents((current) => [...current, event].slice(-1500));
      setExecution((current) => current && current.execution_id === event.execution_id && Date.parse(current.updated_at) <= Date.parse(event.timestamp) ? { ...current, state: event.state, updated_at: event.timestamp } : current);
    };

    const reconcileFromServer = async () => {
      if (reconciling || disposed) return;
      reconciling = true;
      setStream("reconnecting");
      try {
        const [state, page] = await Promise.all([fetchExecution(executionId), fetchExecutionEvents(executionId, cursorRef.current)]);
        if (disposed) return;
        setExecution((current) => current && Date.parse(current.updated_at) > Date.parse(state.updated_at) ? current : state);
        if (page.reconcile_required || (page.events.length && page.events[0].sequence !== cursorRef.current + 1)) {
          const full = await fetchExecutionEvents(executionId, 0);
          setEvents(full.events);
          eventIdsRef.current = new Set(full.events.map((item) => item.sequence));
          cursorRef.current = full.last_sequence;
        } else {
          for (const item of page.events) applyEvent(item);
          cursorRef.current = Math.max(cursorRef.current, page.last_sequence);
        }
      } catch (caught) {
        if (!disposed) setError(caught instanceof Error ? caught.message : "No se pudo reconciliar el estado.");
      } finally {
        reconciling = false;
      }
    };

    const scheduleReconnect = () => {
      if (disposed || retryTimer !== null) return;
      setStream("reconnecting");
      const delay = Math.min(8000, 500 * 2 ** Math.min(attempt, 4));
      attempt += 1;
      retryTimer = window.setTimeout(() => { retryTimer = null; void connect(); }, delay);
    };

    const connect = async () => {
      if (disposed || connecting) return;
      connecting = true;
      setStream(attempt === 0 ? "connecting" : "reconnecting");
      try {
        socket = await openExecutionStream(executionId, cursorRef.current);
        if (disposed) { socket.close(); return; }
        socket.onopen = () => { connecting = false; attempt = 0; setStream("connected"); setError(""); };
        socket.onmessage = (message) => {
          let data: { type?: string; sequence?: number; state?: ExecutionState; event?: ExecutionEvent };
          try { data = JSON.parse(String(message.data)) as typeof data; } catch { void reconcileFromServer(); return; }
          if (data.type === "snapshot" && data.state) {
            setExecution((current) => current && Date.parse(current.updated_at) > Date.parse(data.state!.updated_at) ? current : data.state!);
            cursorRef.current = Math.max(cursorRef.current, data.sequence ?? 0);
          } else if (data.type === "event" && data.event) applyEvent(data.event);
          else if (data.type === "reconcile_required") void reconcileFromServer();
        };
        socket.onerror = () => socket?.close();
        socket.onclose = () => { connecting = false; if (!disposed) scheduleReconnect(); };
      } catch (caught) {
        connecting = false;
        if (!disposed) {
          setError(caught instanceof Error ? caught.message : "No se pudo conectar al flujo de eventos.");
          scheduleReconnect();
        }
      }
    };

    setLoading(true);
    setError("");
    void loadSnapshot()
      .then(() => { if (!disposed) { setLoading(false); void connect(); } })
      .catch((caught: unknown) => { if (!disposed) { setLoading(false); setError(caught instanceof Error ? caught.message : "No se pudo cargar la ejecución."); setStream("disconnected"); } });
    return () => { disposed = true; if (retryTimer !== null) window.clearTimeout(retryTimer); socket?.close(); };
  }, [executionId, loadSnapshot]);

  const controls = useMemo(() => {
    if (!execution) return [];
    return [
      { key: "pause", label: "Pausar", enabled: execution.state === "RUNNING", reason: "Solo se puede solicitar la pausa mientras está en curso." },
      { key: "stop", label: "Detener", enabled: false, reason: "La API actual no ofrece una operación de fin definitivo por ejecución; Pausar interrumpe y conserva el trabajo para reconciliarlo." },
      { key: "resume", label: "Reanudar", enabled: execution.state === "PAUSED" && execution.budget_close?.status !== "REAUTHORIZATION_REQUIRED", reason: "Se requiere estado pausado, interrupción confirmada y presupuesto vigente." },
      { key: "reconcile", label: "Reconciliar", enabled: ["INTERRUPTION_UNCONFIRMED", "RECOVERY_REQUIRED", "BLOCKED", "PUBLICATION_PENDING"].includes(execution.state), reason: "No se requiere reconciliación en este estado." },
    ];
  }, [execution]);

  const runControl = async (action: string) => {
    if (busyAction || !execution) return;
    setBusyAction(action);
    setError("");
    try {
      const updated = action === "pause" ? await pauseExecution(executionId) : action === "resume" ? await resumeExecution(executionId) : await reconcileExecution(executionId);
      setExecution(updated);
      await app.refresh();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "La operación requiere revisión."); }
    finally { setBusyAction(""); }
  };

  const runSimulation = async () => {
    if (!execution || execution.state !== "READY" || !app.testEnvironment || simulating) return;
    setSimulating(true);
    setError("");
    try {
      await simulateExecutionInTestEnvironment(executionId);
      await loadSnapshot();
      await app.refresh();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "La simulación no pudo completarse."); }
    finally { setSimulating(false); }
  };

  const renewBudget = async () => {
    if (!execution || budgetRunning) return;
    setBudgetRunning(true);
    setError("");
    try {
      const config = (points: string): BudgetWindowConfig => ({ mode: "additional", limit_points: Number(points), margin_points: Number(budgetForm.margin), minimum_remaining_points: Number(budgetForm.minimum) });
      const proposal = await api.post<import("../api/types").BudgetProposal>("/api/v1/budgets/proposals", {
        execution_id: execution.execution_id,
        project_id: execution.project_id,
        plan_hash: execution.plan.plan_hash,
        five_hours: config(budgetForm.fiveHours),
        weekly: config(budgetForm.weekly),
      });
      await authorizeBudget(execution.execution_id, proposal);
      await reauthorizeExecutionBudget(execution.execution_id);
      setBudgetModal(false);
      await loadSnapshot();
      await app.refresh();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "La renovación presupuestaria necesita revisión."); }
    finally { setBudgetRunning(false); }
  };

  if (loading) return <Loading label="Recuperando snapshot y eventos persistidos" />;
  if (!execution) return <div className="view-stack"><Notice tone="error" title="Ejecución no disponible">{error || "No se pudo leer el estado persistido."}</Notice><Button onClick={() => app.navigate("#/historial")}><ArrowLeft size={15} /> Volver al historial</Button></div>;

  const stateLabel = statusLabels[execution.state] ?? execution.state;
  const activeSessions = active ? execution.sessions.filter((item) => item.milestone_id === execution.current_milestone) : [];
  const milestoneRatio = `${execution.completed_milestones.length} de ${execution.milestone_order.length}`;
  const publication = execution.publication;
  const continuity = execution.continuity?.at(-1);

  return (
    <div className="view-stack">
      <SectionHeader eyebrow="ESTADO PERSISTIDO" title={String(execution.plan.implementation_id)} description={`${project?.name ?? execution.project_id} · ${execution.branch}`} action={<><Button onClick={() => app.navigate("#/historial")}><ArrowLeft size={15} /> Historial</Button><Button onClick={() => void loadSnapshot()}><RefreshCw size={14} /> Actualizar</Button></>} />
      {error && <Notice tone="error" title="La operación requiere atención">{error}</Notice>}
      {app.testEnvironment && <Notice tone="warning" title="Simulación aislada">La ejecución utiliza el App Server JSON-RPC simulado y cuotas sintéticas. No inicia inferencia real.</Notice>}
      {execution.state === "READY" && <Notice tone="warning" title="La ejecución está preparada">Preparada no significa que haya inferenceado. El inicio live permanece bloqueado; solo el entorno aislado presenta inicio de simulación.</Notice>}
      {execution.stop_reason && <Notice tone="warning" title="Motivo de pausa o bloqueo">{execution.stop_reason}</Notice>}

      <Card className="detail-hero">
        <div className="detail-hero-top"><div className="detail-state-icon"><Activity size={18} /></div><div className="detail-identity"><div><Badge tone={statusTone(execution.state)}>{stateLabel}</Badge><Badge>{execution.mode === "simulation" ? execution.role_turns.some((turn) => turn.source === "codex_protocol_simulation") ? "Protocolo simulado" : "Simulación" : "Ejecución"}</Badge></div><p>{execution.plan.implementation_id} · {project?.name ?? execution.project_id}</p></div><span className={`stream-indicator stream-${stream}`}><span />{stream === "connected" ? "Eventos en directo" : stream === "connecting" ? "Conectando" : stream === "reconnecting" ? "Reconectando" : "Flujo desconectado"}</span></div>
        <div className="detail-facts"><div><span>Rama</span><strong><GitBranch size={14} /> {execution.branch}</strong></div><div><span>Hito actual</span><strong>{execution.current_milestone ?? "Sin hito activo"}</strong></div><div><span>Hitos completados</span><strong>{milestoneRatio}</strong></div><div><span>Último SHA validado</span><strong className="mono">{shortSha(execution.last_validated_sha)}</strong></div><div><span>Modelo</span><strong>gpt-6-luna</strong></div><div><span>Actualizado</span><strong>{formatDate(execution.updated_at)}</strong></div></div>
        <div className="detail-controls">
          {controls.map((control) => <Button key={control.key} disabled={!control.enabled || Boolean(busyAction)} title={!control.enabled ? control.reason : undefined} onClick={() => void runControl(control.key)}>{busyAction === control.key ? "Aplicando…" : control.key === "pause" ? <><Pause size={14} /> Pausar</> : control.key === "stop" ? <><CircleStop size={14} /> Detener</> : control.key === "resume" ? <><Play size={14} /> Reanudar</> : <><RefreshCw size={14} /> Reconciliar</>}</Button>)}
          <small className="control-unavailable">{controls.find((control) => control.key === "stop")?.reason}</small>
          <Button disabled={!execution.budget_close || ["COMPLETED", "FAILED", "CANCELLED"].includes(execution.state)} onClick={() => setBudgetModal(true)}><Sparkles size={14} /> Ampliar presupuesto</Button>
          {app.testEnvironment && execution.state === "READY" && <Button variant="primary" disabled={simulating} onClick={() => void runSimulation()}>{simulating ? "Ejecutando simulación…" : <><Play size={14} /> Iniciar simulación</>}</Button>}
          <Button disabled title="La autorización humana de autonomía real y el cierre del riesgo cooperativo siguen pendientes"><CircleStop size={14} /> Inicio live deshabilitado</Button>
        </div>
      </Card>

      <div className="detail-columns">
        <div className="detail-main-column">
          <Card className="detail-panel"><div className="card-heading-row"><div><p className="eyebrow">PLAN AUTORIZADO</p><h2>Hitos y criterios</h2></div><Badge>{milestoneRatio} completados</Badge></div>
            <ol className="execution-milestone-list">{execution.milestone_order.map((id) => {
              const milestone = execution.milestones[id] ?? {};
              const isComplete = execution.completed_milestones.includes(id);
              return <li key={id} className={isComplete ? "milestone-complete" : id === execution.current_milestone ? "milestone-current" : ""}><span className="milestone-marker">{isComplete ? <CheckCircle2 size={15} /> : <span />}</span><div><div className="milestone-title-row"><strong>{String(milestone.title ?? id)}</strong><Badge tone={statusTone(String(milestone.state ?? "PENDING"))}>{String(milestone.state ?? "PENDING")}</Badge></div><small>{id}{Array.isArray(milestone.depends_on) && milestone.depends_on.length ? ` · depende de ${milestone.depends_on.join(", ")}` : " · sin dependencias"}</small>{Array.isArray(milestone.criteria) && <ul className="criteria-list">{milestone.criteria.map((criterion, index) => <li key={index}>{typeof criterion === "string" ? criterion : JSON.stringify(criterion)}</li>)}</ul>}</div></li>;
            })}</ol>
          </Card>

          <Card className="detail-panel"><div className="card-heading-row"><div><p className="eyebrow">ACTIVIDAD PERSISTIDA</p><h2>Eventos</h2></div><span className="mono subtle-copy">seq {cursorRef.current}</span></div>
            {events.length ? <ol className="event-timeline">{[...events].reverse().slice(0, 80).map((event) => <li key={event.sequence}><span className="timeline-dot" /><div><strong>{humanEvent(event.event)}</strong><small>{formatDate(event.timestamp)} · {event.state} · seq {event.sequence}</small>{Object.keys(event.details).length > 0 && <code>{formatDetails(event.details)}</code>}</div></li>)}</ol> : <p className="subtle-copy">No hay eventos persistidos todavía.</p>}
          </Card>
        </div>
        <div className="detail-side-column">
          <Card className="detail-panel"><p className="eyebrow">SESIONES DEL HITO ACTUAL</p><h2>Roles</h2>{activeSessions.length ? activeSessions.map((session, index) => {
            const role = String(session.role ?? "agent");
            const profile = execution.role_profiles[execution.current_milestone ?? ""]?.[role] ?? {};
            return <div className="session-row" key={`${role}-${String(session.thread_id ?? index)}`}><span className="session-role-icon"><Activity size={14} /></span><div><strong>{roleLabels[role] ?? role}</strong><small>{String(session.mode ?? "sesión")}{session.thread_id ? ` · ${String(session.thread_id)}` : ""}</small></div><Badge>{String(profile.initial_effort ?? "—")} solicitado</Badge><small>{profile.effort_effective == null ? "efectivo desconocido" : `${String(profile.effort_effective)} efectivo`}</small></div>;
          }) : <p className="subtle-copy">No hay sesiones en curso asociadas a este hito. Las sesiones históricas se detallan en el ledger.</p>}
            <div className="compact-ledger"><strong>Ledger de esfuerzo</strong>{Object.entries(execution.effort_ledger ?? {}).slice(-1).flatMap(([milestone, rolesByName]) => Object.entries(rolesByName).map(([role, entry]) => <div key={`${milestone}-${role}`}><span>{milestone} · {roleLabels[role] ?? role}</span><small>{JSON.stringify(entry)}</small></div>))}</div>
          </Card>
          <Card className="detail-panel"><p className="eyebrow">PRESUPUESTO OBSERVADO</p><h2>Consumo y autorizaciones</h2><BudgetSummary budget={budget} /></Card>
          <Card className="detail-panel"><p className="eyebrow">GIT Y RECUPERACIÓN</p><h2>Checkpoints y publicación</h2><dl className="summary-list"><div><dt>Árbol de trabajo</dt><dd className="mono">{execution.worktree_path}</dd></div><div><dt>SHA validado</dt><dd className="mono">{execution.last_validated_sha}</dd></div><div><dt>Checkpoints</dt><dd>{execution.checkpoints.length}</dd></div><div><dt>Publicación</dt><dd>{String(publication.state ?? "Sin publicación")}</dd></div><div><dt>Historial de Git</dt><dd>{execution.git_intents.length} intenciones persistidas</dd></div></dl>
            {execution.findings.length > 0 && <div className="finding-list"><strong>Hallazgos</strong>{execution.findings.slice(-8).reverse().map((finding, index) => <div key={index}><Badge tone={String(finding.severity) === "major" || String(finding.severity) === "blocking" ? "danger" : "warning"}>{String(finding.severity ?? "hallazgo")}</Badge><span>{String(finding.description ?? finding.finding_id ?? "Hallazgo")}</span></div>)}</div>}
            {continuity && <details className="continuity-details"><summary>Continuidad y recuperación</summary><pre>{JSON.stringify(continuity, null, 2)}</pre></details>}
          </Card>
          {execution.stop_reason && <Notice tone="warning" title="Intervención requerida"><AlertTriangle size={14} /> {execution.stop_reason}</Notice>}
        </div>
      </div>

      <Card className="turn-ledger"><p className="eyebrow">TRAZABILIDAD DE TURNOS</p><h2>Intentos, pruebas y resultados</h2>{execution.role_turns.length ? <div className="table-scroll"><table><thead><tr><th>Rol</th><th>Tarea</th><th>Intento</th><th>Esfuerzo</th><th>Resultado</th><th>Duración</th><th>Origen</th></tr></thead><tbody>{execution.role_turns.map((turn, index) => <tr key={`${String(turn.thread_id ?? "thread")}-${String(turn.turn_id ?? turn.operation_id ?? index)}`}><td>{roleLabels[String(turn.role)] ?? String(turn.role)}</td><td>{String(turn.task_id ?? "—")}</td><td>{String(turn.attempt ?? "—")}</td><td>{String(turn.effort_requested ?? "—")} solicitado</td><td>{String(turn.status ?? turn.result_status ?? "—")}</td><td>{typeof turn.duration_ms === "number" ? `${Math.round(turn.duration_ms / 1000)} s` : "—"}</td><td>{String(turn.source ?? "—")}</td></tr>)}</tbody></table></div> : <p className="subtle-copy">Todavía no hay turnos registrados.</p>}
        {execution.checks.length > 0 && <div className="checks-grid">{execution.checks.map((check, index) => <div key={index}><strong>{String(check.command_id ?? check.id ?? "Validación")}</strong><Badge tone={check.exit_code === 0 ? "success" : "danger"}>{check.exit_code === 0 ? "Correcta" : `exit ${String(check.exit_code ?? "desconocido")}`}</Badge><small>{String(check.duration_ms ?? "—")} ms</small></div>)}</div>}
      </Card>

      <Modal open={budgetModal} title="Ampliar presupuesto" description="Una reautorización exige cuota vigente y mantiene el plan, permisos e interrupción actuales." onClose={() => !budgetRunning && setBudgetModal(false)}>
        <Notice tone="warning" title="Sin renovación automática">Se crearán dos propuestas ligadas a las ventanas actuales. Revisa y confirma esta autorización manual.</Notice>
        <div className="form-grid two-columns"><Field label="Puntos extra · 5 horas"><input type="number" min="0" max="100" value={budgetForm.fiveHours} onChange={(event) => setBudgetForm({ ...budgetForm, fiveHours: event.target.value })} /></Field><Field label="Puntos extra · semanal"><input type="number" min="0" max="100" value={budgetForm.weekly} onChange={(event) => setBudgetForm({ ...budgetForm, weekly: event.target.value })} /></Field><Field label="Margen preventivo"><input type="number" min="0" max="100" value={budgetForm.margin} onChange={(event) => setBudgetForm({ ...budgetForm, margin: event.target.value })} /></Field><Field label="Reserva mínima"><input type="number" min="0" max="100" value={budgetForm.minimum} onChange={(event) => setBudgetForm({ ...budgetForm, minimum: event.target.value })} /></Field></div>
        <div className="modal-actions"><Button onClick={() => setBudgetModal(false)} disabled={budgetRunning}>Cancelar</Button><Button variant="primary" onClick={() => void renewBudget()} disabled={budgetRunning}>{budgetRunning ? "Autorizando…" : "Confirmar renovación"}</Button></div>
      </Modal>
    </div>
  );
}

function BudgetSummary({ budget }: { budget: Record<string, unknown> | null }) {
  if (!budget) return <p className="subtle-copy">Sin balance presupuestario disponible.</p>;
  const windows = budget.window_progress as Record<string, Record<string, unknown>> | undefined;
  const authorizations = Array.isArray(budget.authorizations) ? budget.authorizations as Array<Record<string, unknown>> : [];
  return <><Badge tone={budget.status === "READY" ? "success" : "warning"}>{String(budget.status ?? "Desconocido")}</Badge>{windows ? Object.entries(windows).map(([key, value]) => <div className="budget-line" key={key}><span>{key === "five_hours" ? "5 horas" : "Semanal"}</span><strong>{value.cumulative_account_increment_points == null ? "Sin observación" : `${Number(value.cumulative_account_increment_points).toFixed(1)} pp observados`}</strong><small>{value.resets_at ? `Reinicio ${formatDate(String(value.resets_at))}` : "sin reinicio confirmado"}</small></div>) : <p className="subtle-copy">La cuota todavía no tiene consumo observado para esta ejecución.</p>}<div className="compact-ledger"><strong>Historial presupuestario ({authorizations.length})</strong>{authorizations.map((item, index) => <div key={index}><span>{String(item.authorization_id ?? "Autorización")}</span><small>{String(item.authorized_at ?? "fecha desconocida")}</small></div>)}</div></>;
}

function humanEvent(event: string) { return event.replaceAll(".", " · ").replaceAll("_", " "); }
function formatDetails(value: Record<string, unknown>) {
  const safe = Object.fromEntries(Object.entries(value).filter(([key, item]) => !/prompt|token|credential|email|url/i.test(key) && ["string", "number", "boolean"].includes(typeof item)));
  return JSON.stringify(safe);
}
