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
  cancelExecution,
  fetchCodexQuotas,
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
import type { BudgetWindowConfig, CodexQuotas, ExecutionEvent, ExecutionState } from "../api/types";
import { useAppState } from "../AppState";
import { ExecutionResults } from "../components/ExecutionResults";
import { formatDate, roleLabels, shortSha, statusLabels, statusTone } from "../lib/format";
import { Badge, Button, Card, Field, Loading, Modal, Notice, SectionHeader } from "../components/ui";

type StreamState = "connecting" | "connected" | "reconnecting" | "disconnected";

export function ExecutionDetailView({ executionId }: { executionId: string }) {
  const app = useAppState();
  const [execution, setExecution] = useState<ExecutionState | null>(null);
  const [events, setEvents] = useState<ExecutionEvent[]>([]);
  const [budget, setBudget] = useState<Record<string, unknown> | null>(null);
  const [quotaObservation, setQuotaObservation] = useState<CodexQuotas | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [stream, setStream] = useState<StreamState>("connecting");
  const [busyAction, setBusyAction] = useState("");
  const [simulating, setSimulating] = useState(false);
  const [budgetModal, setBudgetModal] = useState(false);
  const [budgetRunning, setBudgetRunning] = useState(false);
  const [cancelModal, setCancelModal] = useState(false);
  const [budgetForm, setBudgetForm] = useState({ fiveHours: "10", weekly: "15", margin: "3", minimum: "5" });
  const processedSequenceRef = useRef(0);
  const snapshotSequenceRef = useRef(0);
  const eventIdsRef = useRef(new Set<number>());
  const project = app.projects.find((item) => item.id === execution?.project_id);
  const active = Boolean(execution && ["RUNNING", "STOPPING", "INTERRUPTION_UNCONFIRMED", "PUBLICATION_PENDING"].includes(execution.state));
  const refreshBudget = useCallback(async () => {
    const [budgetResult, quotaResult] = await Promise.allSettled([fetchBudget(executionId), fetchCodexQuotas()]);
    if (budgetResult.status === "fulfilled") setBudget(budgetResult.value);
    if (quotaResult.status === "fulfilled") setQuotaObservation(quotaResult.value);
  }, [executionId]);

  const loadSnapshot = useCallback(async () => {
    const [state, eventPage, budgetState] = await Promise.all([
      fetchExecution(executionId),
      fetchExecutionEvents(executionId, 0),
      fetchBudget(executionId).catch(() => null),
    ]);
    setExecution((current) => current && Date.parse(current.updated_at) > Date.parse(state.updated_at) ? current : state);
    setBudget(budgetState);
    const ordered = [...eventPage.events].sort((left, right) => left.sequence - right.sequence);
    let sequence = 0;
    for (const event of ordered) {
      if (event.sequence !== sequence + 1) throw new Error("El historial de eventos necesita reconciliación.");
      sequence = event.sequence;
    }
    if (eventPage.reconcile_required || sequence !== eventPage.last_sequence) {
      throw new Error("El snapshot y el historial de eventos no coinciden.");
    }
    setEvents(ordered);
    eventIdsRef.current = new Set(ordered.map((item) => item.sequence));
    processedSequenceRef.current = sequence;
    snapshotSequenceRef.current = Math.max(snapshotSequenceRef.current, sequence);
    return eventPage.last_sequence;
  }, [executionId]);

  useEffect(() => {
    const timer = window.setInterval(() => void refreshBudget(), active ? 30_000 : 60_000);
    return () => window.clearInterval(timer);
  }, [active, refreshBudget]);

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let retryTimer: number | null = null;
    let attempt = 0;
    let reconciling = false;
    let connecting = false;

    const appendEvent = (event: ExecutionEvent) => {
      if (event.sequence <= processedSequenceRef.current || eventIdsRef.current.has(event.sequence)) return true;
      if (event.sequence !== processedSequenceRef.current + 1) return false;
      processedSequenceRef.current = event.sequence;
      eventIdsRef.current.add(event.sequence);
      setEvents((current) => [...current, event].slice(-1500));
      setExecution((current) => current && current.execution_id === event.execution_id && Date.parse(current.updated_at) <= Date.parse(event.timestamp) ? { ...current, state: event.state, updated_at: event.timestamp } : current);
      if (/^(quota|budget)\./.test(event.event)) void refreshBudget();
      return true;
    };

    const applyEvent = (event: ExecutionEvent) => {
      if (!appendEvent(event)) void reconcileFromServer();
    };

    const replaceEventPage = (page: Awaited<ReturnType<typeof fetchExecutionEvents>>) => {
      const ordered = [...page.events].sort((left, right) => left.sequence - right.sequence);
      let sequence = 0;
      for (const event of ordered) {
        if (event.sequence !== sequence + 1) return false;
        sequence = event.sequence;
      }
      if (page.reconcile_required || sequence !== page.last_sequence) return false;
      setEvents(ordered.slice(-1500));
      eventIdsRef.current = new Set(ordered.map((item) => item.sequence));
      processedSequenceRef.current = sequence;
      snapshotSequenceRef.current = Math.max(snapshotSequenceRef.current, sequence);
      return true;
    };

    const reconcileFromServer = async () => {
      if (reconciling || disposed) return;
      reconciling = true;
      setStream("reconnecting");
      try {
        const requestedAfter = processedSequenceRef.current;
        const [state, page] = await Promise.all([fetchExecution(executionId), fetchExecutionEvents(executionId, requestedAfter)]);
        if (disposed) return;
        setExecution((current) => current && Date.parse(current.updated_at) > Date.parse(state.updated_at) ? current : state);
        let replayed = true;
        for (const item of page.events) {
          if (!appendEvent(item)) { replayed = false; break; }
        }
        if (!replayed || page.reconcile_required || processedSequenceRef.current !== page.last_sequence) {
          const full = await fetchExecutionEvents(executionId, 0);
          if (!replaceEventPage(full)) throw new Error("No se pudo reconstruir una secuencia continua de eventos.");
        }
        snapshotSequenceRef.current = Math.max(snapshotSequenceRef.current, page.last_sequence);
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
      retryTimer = window.setTimeout(() => {
        retryTimer = null;
        void api.renewLocalToken().catch(() => undefined).finally(() => connect());
      }, delay);
    };

    const connect = async () => {
      if (disposed || connecting) return;
      connecting = true;
      setStream(attempt === 0 ? "connecting" : "reconnecting");
      try {
        socket = await openExecutionStream(executionId, processedSequenceRef.current);
        if (disposed) { socket.close(); return; }
        socket.onopen = () => { connecting = false; attempt = 0; setStream("connected"); setError(""); };
        socket.onmessage = (message) => {
          let data: { type?: string; sequence?: number; state?: ExecutionState; event?: ExecutionEvent };
          try { data = JSON.parse(String(message.data)) as typeof data; } catch { void reconcileFromServer(); return; }
          if (data.type === "snapshot" && data.state) {
            setExecution((current) => current && Date.parse(current.updated_at) > Date.parse(data.state!.updated_at) ? current : data.state!);
            snapshotSequenceRef.current = Math.max(snapshotSequenceRef.current, data.sequence ?? 0);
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

    void loadSnapshot()
      .then(() => { if (!disposed) { setLoading(false); setError(""); void connect(); } })
      .catch((caught: unknown) => { if (!disposed) { setLoading(false); setError(caught instanceof Error ? caught.message : "No se pudo cargar la ejecución."); setStream("disconnected"); } });
    return () => {
      disposed = true;
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      if (socket) {
        socket.onopen = null;
        socket.onmessage = null;
        socket.onerror = null;
        socket.onclose = null;
        socket.close();
      }
    };
  }, [executionId, loadSnapshot, refreshBudget]);

  const controls = useMemo(() => {
    if (!execution) return [];
    return [
      { key: "pause", label: "Pausar", enabled: ["READY", "RUNNING"].includes(execution.state), reason: "Solo se puede solicitar la pausa mientras está preparada o en curso." },
      { key: "stop", label: "Detener", enabled: ["READY", "RUNNING", "STOPPING", "PAUSED", "INTERRUPTION_UNCONFIRMED"].includes(execution.state), reason: "La parada definitiva solo está disponible antes de un estado terminal." },
      { key: "resume", label: "Reanudar", enabled: execution.state === "PAUSED" && execution.budget_close?.status !== "REAUTHORIZATION_REQUIRED", reason: "Se requiere estado pausado, interrupción confirmada y presupuesto vigente." },
      { key: "reconcile", label: "Reconciliar", enabled: ["INTERRUPTION_UNCONFIRMED", "RECOVERY_REQUIRED", "BLOCKED", "PUBLICATION_PENDING"].includes(execution.state), reason: "No se requiere reconciliación en este estado." },
    ];
  }, [execution]);

  const runControl = async (action: string) => {
    if (busyAction || !execution) return;
    setBusyAction(action);
    setError("");
    try {
      const updated = action === "pause" ? await pauseExecution(executionId) : action === "resume" ? await resumeExecution(executionId) : action === "stop" ? await cancelExecution(executionId) : await reconcileExecution(executionId);
      setExecution(updated);
      if (action === "stop") setCancelModal(false);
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
  const roleStatuses = getRoleStatuses(execution);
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
          {controls.map((control) => <Button key={control.key} disabled={!control.enabled || Boolean(busyAction)} title={!control.enabled ? control.reason : undefined} onClick={() => control.key === "stop" ? setCancelModal(true) : void runControl(control.key)}>{busyAction === control.key ? "Aplicando…" : control.key === "pause" ? <><Pause size={14} /> Pausar</> : control.key === "stop" ? <><CircleStop size={14} /> Detener definitivamente</> : control.key === "resume" ? <><Play size={14} /> Reanudar</> : <><RefreshCw size={14} /> Reconciliar</>}</Button>)}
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
              return <li key={id} className={isComplete ? "milestone-complete" : id === execution.current_milestone ? "milestone-current" : ""}><span className="milestone-marker">{isComplete ? <CheckCircle2 size={15} /> : <span />}</span><div><div className="milestone-title-row"><strong>{String(milestone.title ?? id)}</strong><Badge tone={statusTone(String(milestone.state ?? "PENDING"))}>{String(milestone.state ?? "PENDING")}</Badge></div><small>{id}{Array.isArray(milestone.depends_on) && milestone.depends_on.length ? ` · depende de ${milestone.depends_on.join(", ")}` : " · sin dependencias"}</small>{Array.isArray(milestone.criteria) && <ul className="criteria-list">{milestone.criteria.map((criterion, index) => <li key={index}>{typeof criterion === "string" ? criterion : JSON.stringify(criterion)}</li>)}</ul>}{typeof milestone.evidence_requirements === "object" && milestone.evidence_requirements !== null && Object.keys(milestone.evidence_requirements).length > 0 && <details className="continuity-details"><summary>Evidencia solicitada por el plan</summary><pre>{JSON.stringify(milestone.evidence_requirements, null, 2)}</pre><small>La configuración no autoriza por sí sola abrir URLs ni ejecutar comandos.</small></details>}</div></li>;
            })}</ol>
          </Card>

          <Card className="detail-panel"><div className="card-heading-row"><div><p className="eyebrow">ACTIVIDAD PERSISTIDA</p><h2>Eventos</h2></div><span className="mono subtle-copy">último evento recibido seq {events.at(-1)?.sequence ?? 0}</span></div>
            {events.length ? <ol className="event-timeline">{[...events].reverse().slice(0, 80).map((event) => <li key={event.sequence}><span className="timeline-dot" /><div><strong>{humanEvent(event.event)}</strong><small>{formatDate(event.timestamp)} · {event.state} · seq {event.sequence}</small>{Object.keys(event.details).length > 0 && <code>{formatDetails(event.details)}</code>}</div></li>)}</ol> : <p className="subtle-copy">No hay eventos persistidos todavía.</p>}
          </Card>
        </div>
        <div className="detail-side-column">
          <Card className="detail-panel"><p className="eyebrow">EVIDENCIA DE TURNO</p><h2>Roles</h2>{roleStatuses.map((row) => <div className="session-row" key={row.role}><span className="session-role-icon"><Activity size={14} /></span><div><strong>{roleLabels[row.role] ?? row.role}</strong><small>{row.task ? `Tarea ${row.task}` : "Sin tarea actual asociada"}{row.session ? ` · sesión ${row.session}` : ""}</small><small>{row.activity}</small></div><Badge>{row.status}</Badge><div><small>{row.effort} solicitado</small><small>{row.effective}</small><small>{row.elapsed}</small></div></div>)}
            <div className="compact-ledger"><strong>Ledger de esfuerzo</strong>{Object.entries(execution.effort_ledger ?? {}).slice(-1).flatMap(([milestone, rolesByName]) => Object.entries(rolesByName).map(([role, entry]) => <div key={`${milestone}-${role}`}><span>{milestone} · {roleLabels[role] ?? role}</span><small>{JSON.stringify(entry)}</small></div>))}</div>
          </Card>
      <Card className="detail-panel"><p className="eyebrow">PRESUPUESTO OBSERVADO</p><h2>Consumo y autorizaciones</h2><BudgetSummary budget={budget} quotas={quotaObservation} /></Card>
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
      <ExecutionResults executionId={executionId} />

      <Modal open={budgetModal} title="Ampliar presupuesto" description="Una reautorización exige cuota vigente y mantiene el plan, permisos e interrupción actuales." onClose={() => !budgetRunning && setBudgetModal(false)}>
        <Notice tone="warning" title="Sin renovación automática">Se crearán dos propuestas ligadas a las ventanas actuales. Revisa y confirma esta autorización manual.</Notice>
        <div className="form-grid two-columns"><Field label="Puntos extra · 5 horas"><input type="number" min="0" max="100" value={budgetForm.fiveHours} onChange={(event) => setBudgetForm({ ...budgetForm, fiveHours: event.target.value })} /></Field><Field label="Puntos extra · semanal"><input type="number" min="0" max="100" value={budgetForm.weekly} onChange={(event) => setBudgetForm({ ...budgetForm, weekly: event.target.value })} /></Field><Field label="Margen preventivo"><input type="number" min="0" max="100" value={budgetForm.margin} onChange={(event) => setBudgetForm({ ...budgetForm, margin: event.target.value })} /></Field><Field label="Reserva mínima"><input type="number" min="0" max="100" value={budgetForm.minimum} onChange={(event) => setBudgetForm({ ...budgetForm, minimum: event.target.value })} /></Field></div>
        <div className="modal-actions"><Button onClick={() => setBudgetModal(false)} disabled={budgetRunning}>Cancelar</Button><Button variant="primary" onClick={() => void renewBudget()} disabled={budgetRunning}>{budgetRunning ? "Autorizando…" : "Confirmar renovación"}</Button></div>
      </Modal>
      <Modal open={cancelModal} title="Detener definitivamente" description="Esta operación finaliza esta ejecución; Pausar permite continuarla más adelante." onClose={() => !busyAction && setCancelModal(false)}>
        <Notice tone="warning" title="Se conservará el trabajo">Agent Studio cerrará la admisión de turnos, solicitará y reconciliará la interrupción, y conservará archivos, worktree, checkpoints e historial. Si no puede confirmar que su actividad terminó, la ejecución quedará no confirmada; no se borrará nada.</Notice>
        <div className="modal-actions"><Button onClick={() => setCancelModal(false)} disabled={Boolean(busyAction)}>Volver</Button><Button variant="danger" onClick={() => void runControl("stop")} disabled={Boolean(busyAction)}>{busyAction === "stop" ? "Reconciliando…" : "Confirmar parada definitiva"}</Button></div>
      </Modal>
    </div>
  );
}

function BudgetSummary({ budget, quotas }: { budget: Record<string, unknown> | null; quotas: CodexQuotas | null }) {
  if (!budget) return <p className="subtle-copy">Sin balance presupuestario disponible.</p>;
  const windows = budget.window_progress as Record<string, Record<string, unknown>> | undefined;
  const observedWindows = quotas?.windows;
  const authorizations = Array.isArray(budget.authorizations) ? budget.authorizations as Array<Record<string, unknown>> : [];
  const balance = budget.balance as Record<string, unknown> | undefined;
  const fresh = quotas?.freshness?.state === "fresh" && quotas.freshness.event_continuity_valid;
  const used = (windowName: "five_hours" | "weekly") => observedWindows?.[windowName];
  return <><Badge tone={budget.status === "READY" ? "success" : "warning"}>{String(budget.status ?? "Desconocido")}</Badge><Badge tone={fresh ? "success" : "warning"}>{fresh ? "Observación reciente" : "Observación obsoleta o ausente"}</Badge>{(["five_hours", "weekly"] as const).map((key) => { const window = used(key); const progress = windows?.[key]; return <div className="budget-line" key={key}><span>{key === "five_hours" ? "5 horas" : "Semanal"}</span><strong>{progress?.cumulative_account_increment_points == null ? "Incremento no observado" : `${Number(progress.cumulative_account_increment_points).toFixed(1)} pp observados`}</strong><small>{window ? `${window.used_percent}% usado · ${window.remaining_percent}% restante` : "Consumo de cuenta no disponible"} · {window?.resets_at ? `reinicio ${formatDate(window.resets_at)}` : "sin reinicio confirmado"}</small></div>; })}<small>Muestra de cuota: {formatDate(quotas?.sampled_at)} · ventana compartida, sin atribución por agente.</small><div className="compact-ledger"><strong>Balance final</strong><small>Fase: {String(balance?.phase ?? "sin balance final")} · frescura: {String(balance?.final_freshness ?? "desconocida")} · observación {formatDate(String(balance?.final_observed_at ?? ""))}</small><strong>Historial presupuestario ({authorizations.length})</strong>{authorizations.map((item, index) => <div key={String(item.authorization_id ?? index)}><span>{String(item.authorization_id ?? "Autorización")}</span><small>{formatDate(String(item.authorized_at ?? ""))} · {String(item.status ?? "registrada")}</small></div>)}{Array.isArray(budget.history) && (budget.history as Array<Record<string, unknown>>).slice(-8).map((item, index) => <div key={`history-${index}`}><span>{String(item.event ?? "Evento presupuestario")}</span><small>{formatDate(String(item.timestamp ?? ""))} · {String(item.status ?? item.reason ?? "")}</small></div>)}</div></>;
}

function getRoleStatuses(execution: ExecutionState) {
  const roles = ["orchestrator", "implementer", "validator"];
  const currentMilestone = execution.current_milestone;
  return roles.map((role) => {
    const turns = execution.role_turns.filter((item) => item.role === role && item.milestone_id === currentMilestone);
    const turn = turns.at(-1);
    const profile = execution.role_profiles[currentMilestone ?? ""]?.[role] ?? {};
    const ledger = execution.effort_ledger[currentMilestone ?? ""]?.[role] ?? {};
    const status = turn ? roleTurnLabel(String(turn.status ?? "unknown"), Boolean(turn.compacted)) : roleMilestoneStatus(role, execution);
    const started = typeof turn?.started_at === "string" ? Date.parse(turn.started_at) : NaN;
    const elapsed = typeof turn?.duration_ms === "number" ? `${Math.round(turn.duration_ms / 1000)} s` : Number.isFinite(started) && ["Trabajando", "Preparando sesión"].includes(status) ? `${Math.max(0, Math.round((Date.now() - started) / 1000))} s observables` : "tiempo no disponible";
    const history = Array.isArray(ledger.history) ? ledger.history as Array<Record<string, unknown>> : [];
    return {
      role,
      status,
      task: String(turn?.task_id ?? (execution.current_task && role === "implementer" ? execution.current_task : "")),
      session: typeof turn?.session_id === "string" ? turn.session_id : "",
      activity: turn ? `Última actividad objetiva: ${formatDate(String(turn.completed_at ?? turn.started_at ?? ""))}` : "Sin turno confirmado para el hito actual.",
      effort: String(ledger.current ?? profile.initial_effort ?? "—") + (ledger.current && profile.initial_effort && ledger.current !== profile.initial_effort ? ` · inicial ${String(profile.initial_effort)}` : ""),
      effective: turn?.effective_effort_confirmed === true && turn.effective_effort ? `${String(turn.effective_effort)} efectivo confirmado` : "esfuerzo efectivo desconocido",
      elapsed: `${history.length} escalados autorizados · ${elapsed}`,
    };
  });
}

function roleTurnLabel(status: string, compacted: boolean) {
  if (status === "start_pending") return "Preparando sesión";
  if (status === "inProgress") return "Trabajando";
  if (status === "completed") return "Completado";
  if (status === "failed") return compacted ? "Recuperando contexto" : "Bloqueado";
  if (status === "interrupted" || status === "cancelled") return "Interrumpido";
  if (status === "declined") return "Bloqueado";
  return "Estado desconocido";
}

function roleMilestoneStatus(role: string, execution: ExecutionState) {
  if (execution.state === "STOPPING") return "Interrumpiendo";
  if (["PAUSED", "INTERRUPTION_UNCONFIRMED", "RECOVERY_REQUIRED"].includes(execution.state)) return "Interrumpido";
  if (["BLOCKED", "FAILED"].includes(execution.state)) return "Bloqueado";
  if (execution.state === "COMPLETED" || execution.state === "CANCELLED") return "Completado";
  const milestone = execution.milestones[execution.current_milestone ?? ""];
  const milestoneState = String(milestone?.state ?? "");
  if (role === "orchestrator" && milestoneState === "ORCHESTRATING") return "Esperando resultado";
  if (role === "implementer" && milestoneState === "IMPLEMENTING") return "Pendiente";
  if (role === "validator" && milestoneState === "VALIDATING") return "Validando";
  if (milestoneState === "CORRECTING" && role === "implementer") return "Corrigiendo";
  return "Pendiente";
}

function humanEvent(event: string) { return event.replaceAll(".", " · ").replaceAll("_", " "); }
function formatDetails(value: Record<string, unknown>) {
  const safe = Object.fromEntries(Object.entries(value).filter(([key, item]) => !/prompt|token|credential|email|url/i.test(key) && ["string", "number", "boolean"].includes(typeof item)));
  return JSON.stringify(safe);
}
