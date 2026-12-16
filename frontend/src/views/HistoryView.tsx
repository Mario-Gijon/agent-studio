import { useMemo, useState } from "react";
import { AlertTriangle, ArrowUpRight, GitBranch, RotateCcw, Search } from "lucide-react";
import { api } from "../api";
import type { ExecutionState } from "../api/types";
import { useAppState } from "../AppState";
import { formatDate, shortSha, statusLabels, statusTone } from "../lib/format";
import { ExecutionResults } from "../components/ExecutionResults";
import { Badge, Button, Card, EmptyState, Field, Modal, Notice, SectionHeader } from "../components/ui";

type RecoveryAction = { execution: ExecutionState; kind: "branch" | "revert"; sha: string } | null;

export function HistoryView() {
  const app = useAppState();
  const [projectFilter, setProjectFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [dateFilter, setDateFilter] = useState("");
  const [query, setQuery] = useState("");
  const [recovery, setRecovery] = useState<RecoveryAction>(null);
  const [branchName, setBranchName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [resultsExecutionId, setResultsExecutionId] = useState("");

  const stateOptions = useMemo(() => [...new Set(app.executions.map((item) => item.state))].sort(), [app.executions]);
  const filtered = useMemo(() => app.executions.filter((item) => {
    const project = app.projects.find((projectItem) => projectItem.id === item.project_id);
    const search = `${item.plan.implementation_id} ${item.branch} ${project?.name ?? ""}`.toLowerCase();
    return (!projectFilter || item.project_id === projectFilter)
      && (!statusFilter || item.state === statusFilter)
      && (!dateFilter || item.created_at.slice(0, 10) === dateFilter)
      && (!query || search.includes(query.toLowerCase()));
  }), [app.executions, app.projects, projectFilter, statusFilter, dateFilter, query]);

  const recover = async () => {
    if (!recovery || busy) return;
    setBusy(true);
    setError("");
    try {
      if (recovery.kind === "branch") {
        const branch = branchName.trim();
        if (!branch) throw new Error("Indica el nombre de la rama nueva.");
        await api.post(`/api/v1/preparations/${encodeURIComponent(recovery.execution.preparation_id)}/recoveries/branch`, {
          branch,
          source_sha: recovery.sha,
        });
      } else {
        await api.post(`/api/v1/preparations/${encodeURIComponent(recovery.execution.preparation_id)}/recoveries/revert`, {
          commit_sha: recovery.sha,
        });
      }
      await app.refresh();
      setRecovery(null);
      app.notify(recovery.kind === "branch" ? "Nueva rama de recuperación creada." : "Revert explícito creado; el trabajo original permanece en el historial.", "success");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "La operación Git no pudo completarse.");
    } finally { setBusy(false); }
  };

  return (
    <div className="view-stack">
      <SectionHeader eyebrow="ESTADOS PERSISTIDOS" title="Historial" description="Consulta ejecuciones anteriores, checkpoints y resultados verificables." action={<Button onClick={() => void app.refresh()}><Search size={14} /> Actualizar</Button>} />
      {error && <Notice tone="error" title="La recuperación requiere revisión">{error}</Notice>}
      <Card className="history-filters"><Field label="Buscar implementación o rama"><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Nombre, rama…" /></Field><Field label="Proyecto"><select value={projectFilter} onChange={(event) => setProjectFilter(event.target.value)}><option value="">Todos</option>{app.projects.map((project) => <option value={project.id} key={project.id}>{project.name}</option>)}</select></Field><Field label="Estado"><select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="">Todos</option>{stateOptions.map((item) => <option value={item} key={item}>{statusLabels[item] ?? item}</option>)}</select></Field><Field label="Fecha"><input type="date" value={dateFilter} onChange={(event) => setDateFilter(event.target.value)} /></Field></Card>
      <Card className="history-list-card"><div className="card-heading-row"><div><p className="eyebrow">REGISTRO LOCAL</p><h2>Ejecuciones <span className="count-pill">{filtered.length}</span></h2></div></div>
        {filtered.length ? <div className="history-list">{filtered.map((execution) => {
          const project = app.projects.find((item) => item.id === execution.project_id);
          const complete = execution.completed_milestones.length;
          const total = execution.milestone_order.length;
          const checkpoints = execution.checkpoints;
          const publicationState = execution.publication.state;
          const published = publicationState === "VERIFIED";
          const allowedRecovery = Boolean(execution.preparation_id && execution.last_validated_sha && !["RUNNING", "STOPPING", "INTERRUPTION_UNCONFIRMED"].includes(execution.state));
          return <div className="history-row" key={execution.execution_id}>
            <div className="history-row-mark"><GitBranch size={16} /></div>
            <div className="history-row-main"><div className="history-title"><strong>{execution.plan.implementation_id}</strong><Badge tone={statusTone(execution.state)}>{statusLabels[execution.state] ?? execution.state}</Badge></div><p>{project?.name ?? execution.project_id} · <span className="mono">{execution.branch}</span> · {formatDate(execution.created_at)}</p><div className="history-row-meta"><span>{complete}/{total} hitos</span><span>SHA validado <code>{shortSha(execution.last_validated_sha)}</code></span><span>{checkpoints.length} checkpoints</span><span>Publicación: {published ? "remoto verificado" : String(publicationState ?? "pendiente")}</span></div>{execution.stop_reason && <small className="history-stop-reason"><AlertTriangle size={13} /> {execution.stop_reason}</small>}</div>
            <div className="history-row-actions"><Button size="small" onClick={() => app.navigate(`#/ejecucion/${encodeURIComponent(execution.execution_id)}`)}>Detalle <ArrowUpRight size={14} /></Button><Button size="small" onClick={() => setResultsExecutionId(execution.execution_id)}>Resultados</Button>{allowedRecovery && <><Button size="small" onClick={() => { setRecovery({ execution, kind: "branch", sha: execution.last_validated_sha }); setBranchName(`recovery/${execution.plan.implementation_id}`); }} title="Crear rama nueva desde el último SHA validado"><GitBranch size={14} /> Rama</Button>{checkpoints.some((checkpoint) => typeof checkpoint.commit_sha === "string") && <Button size="small" onClick={() => { const latest = [...checkpoints].reverse().find((checkpoint) => typeof checkpoint.commit_sha === "string"); if (latest) setRecovery({ execution, kind: "revert", sha: String(latest.commit_sha) }); }} title="Elegir un checkpoint para revertir"><RotateCcw size={14} /> Revert</Button>}</>}</div>
          </div>;
        })}</div> : <EmptyState title="No hay ejecuciones para estos filtros" message={app.executions.length ? "Prueba otros filtros o elimina la búsqueda." : "Las ejecuciones autorizadas aparecerán aquí con sus checkpoints y resultados."} action={!app.executions.length ? <Button variant="primary" onClick={() => app.navigate("#/nueva")}>Preparar ejecución</Button> : undefined} />}
      </Card>
      <Modal open={Boolean(recovery)} title={recovery?.kind === "branch" ? "Crear una rama desde SHA validado" : "Crear revert explícito"} description="El backend revisará el estado actual y mostrará cualquier incompatibilidad. No elimina el historial original." onClose={() => !busy && setRecovery(null)}>
        {recovery && <>
          <Notice tone="warning" title="Consecuencia Git">{recovery.kind === "branch" ? "Se creará una nueva rama local a partir del último SHA validado. No se mueve la rama original ni se crea un worktree automáticamente." : "Se creará un commit revert explícito en la preparación. El commit original y su evidencia permanecen."}</Notice>
          <div className="recovery-target"><span>SHA origen</span><code>{recovery.sha}</code><span>Rama original</span><code>{recovery.execution.branch}</code></div>
          {recovery.kind === "branch" && <Field label="Nombre de rama nueva" required><input value={branchName} onChange={(event) => setBranchName(event.target.value)} /></Field>}
          {recovery.kind === "revert" && <Field label="Checkpoint validado"><select aria-label="Checkpoint validado" value={recovery.sha} onChange={(event) => setRecovery({ ...recovery, sha: event.target.value })}>{recovery.execution.checkpoints.filter((checkpoint) => typeof checkpoint.commit_sha === "string").map((checkpoint) => <option value={String(checkpoint.commit_sha)} key={String(checkpoint.commit_sha)}>{String(checkpoint.milestone_id ?? "Hito")} · {shortSha(String(checkpoint.commit_sha))}</option>)}</select></Field>}
          <div className="modal-actions"><Button onClick={() => setRecovery(null)} disabled={busy}>Cancelar</Button><Button variant="primary" onClick={() => void recover()} disabled={busy}>{busy ? "Validando Git…" : recovery.kind === "branch" ? "Crear rama de recuperación" : "Crear revert explícito"}</Button></div>
        </>}
      </Modal>
      <Modal open={Boolean(resultsExecutionId)} title="Resultados de la ejecución" description="Informes parciales o completos y evidencias persistidas." onClose={() => setResultsExecutionId("")} wide>
        {resultsExecutionId && <ExecutionResults executionId={resultsExecutionId} compact />}
      </Modal>
    </div>
  );
}
