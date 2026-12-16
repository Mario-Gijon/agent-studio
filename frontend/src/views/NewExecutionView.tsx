import { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  CheckCircle2,
  ChevronRight,
  GitBranch,
  LockKeyhole,
} from "lucide-react";
import {
  authorizeBudget,
  authorizeExecution,
  authorizePreparation,
  createPreparationWorktree,
  fetchBudget,
  fetchExecution,
  fetchPlanDetails,
  fetchPlans,
  fetchPreparation,
  fetchProjectReview,
  proposeBudget,
  proposeExecution,
  proposePreparation,
} from "../api";
import type {
  BudgetProposal,
  BudgetWindowConfig,
  ExecutionPolicy,
  GitReview,
  PlanDetails,
  PlanSummary,
  Preparation,
  RolePermission,
} from "../api/types";
import { useAppState } from "../AppState";
import { parsePathList, shortSha } from "../lib/format";
import { Badge, Button, Card, Field, Loading, Modal, Notice, SectionHeader } from "../components/ui";

type RoleName = "orchestrator" | "implementer" | "validator";
type ScopeInput = { implementer: string; deliverables: string; evidence: string };
type RoleInput = { sandbox: RolePermission["sandbox"]; network: boolean; roots: string; confirmRoots: boolean };
type BudgetInput = { mode: "additional" | "all"; points: string; margin: string; minimum: string };

const roles: RoleName[] = ["orchestrator", "implementer", "validator"];
const roleTitles: Record<RoleName, string> = {
  orchestrator: "Orchestrator",
  implementer: "Implementer",
  validator: "Validator",
};
const blankBudget: BudgetInput = { mode: "additional", points: "10", margin: "3", minimum: "5" };

export function NewExecutionView({ projectId }: { projectId?: string }) {
  const app = useAppState();
  const query = new URLSearchParams(window.location.hash.split("?", 2)[1] ?? "");
  const initialProjectId = projectId ?? query.get("project") ?? "";
  const [selectedProjectId, setSelectedProjectId] = useState(initialProjectId);
  const [selectedPlanId, setSelectedPlanId] = useState(query.get("plan") ?? "");
  const [review, setReview] = useState<GitReview | null>(null);
  const [plans, setPlans] = useState<PlanSummary[]>([]);
  const [plan, setPlan] = useState<PlanDetails | null>(null);
  const [loadingProject, setLoadingProject] = useState(Boolean(initialProjectId));
  const [loadingError, setLoadingError] = useState("");
  const [baseRef, setBaseRef] = useState("");
  const [targetBranch, setTargetBranch] = useState("");
  const [branchMode, setBranchMode] = useState<"new" | "continue">("new");
  const [remote, setRemote] = useState("");
  const [scopes, setScopes] = useState<Record<string, ScopeInput>>({});
  const [commandSelections, setCommandSelections] = useState<Record<string, string[]>>({});
  const [roleInputs, setRoleInputs] = useState<Record<RoleName, RoleInput>>({
    orchestrator: { sandbox: "read-only", network: false, roots: "", confirmRoots: false },
    implementer: { sandbox: "workspace-write", network: false, roots: "", confirmRoots: false },
    validator: { sandbox: "read-only", network: false, roots: "", confirmRoots: false },
  });
  const [fiveHours, setFiveHours] = useState<BudgetInput>(blankBudget);
  const [weekly, setWeekly] = useState<BudgetInput>({ ...blankBudget, points: "15" });
  const [allowCheckpoint, setAllowCheckpoint] = useState(false);
  const [allowPublish, setAllowPublish] = useState(false);
  const [maxCorrections, setMaxCorrections] = useState(1);
  const [proposalOpen, setProposalOpen] = useState(false);
  const [preparation, setPreparation] = useState<Preparation | null>(null);
  const [budgetProposal, setBudgetProposal] = useState<BudgetProposal | null>(null);
  const [executionId, setExecutionId] = useState("");
  const [proposalError, setProposalError] = useState("");
  const [preparing, setPreparing] = useState(false);
  const [authorizing, setAuthorizing] = useState(false);
  const [partialAuthorization, setPartialAuthorization] = useState(false);
  const [reviewedPolicy, setReviewedPolicy] = useState<ExecutionPolicy | null>(null);
  const [reviewedSnapshot, setReviewedSnapshot] = useState("");
  const [partialState, setPartialState] = useState<Record<string, string> | null>(null);

  const project = useMemo(() => app.projects.find((item) => item.id === selectedProjectId) ?? null, [app.projects, selectedProjectId]);
  const protectedBranches = new Set((app.settings?.protected_branches ?? ["main", "master"]).map((item) => item.toLowerCase()));
  const branchIsProtected = protectedBranches.has(targetBranch.trim().toLowerCase());
  const branches = review?.git.local_branches ?? [];

  useEffect(() => {
    let active = true;
    if (!selectedProjectId) return;
    Promise.all([fetchProjectReview(selectedProjectId), fetchPlans(selectedProjectId)])
      .then(([nextReview, nextPlans]) => {
        if (!active) return;
        setReview(nextReview);
        setPlans(nextPlans.plans);
        setSelectedPlanId((current) => nextPlans.plans.some((item) => item.id === current)
          ? current
          : nextPlans.plans[0]?.id ?? "");
        setBaseRef(nextReview.git.current_branch ?? nextReview.git.local_branches.find((item) => item !== "main" && item !== "master") ?? "main");
        setRemote(nextReview.git.remotes.find((item) => item.push_compatible)?.name ?? "");
      })
      .catch((error: unknown) => { if (active) setLoadingError(error instanceof Error ? error.message : "No se pudo consultar el proyecto."); })
      .finally(() => { if (active) setLoadingProject(false); });
    return () => { active = false; };
  }, [selectedProjectId]);

  useEffect(() => {
    let active = true;
    if (!selectedProjectId || !selectedPlanId) return;
    fetchPlanDetails(selectedProjectId, selectedPlanId)
      .then((value) => {
        if (!active) return;
        setPlan(value);
        const nextScopes: Record<string, ScopeInput> = {};
        const nextCommands: Record<string, string[]> = {};
        for (const milestone of value.manifest.milestones) {
          nextScopes[milestone.id] = { implementer: "", deliverables: "", evidence: "" };
          nextCommands[milestone.id] = (milestone.validation?.commands ?? [])
            .filter((item) => item.required)
            .map((item) => item.id);
        }
        setScopes(nextScopes);
        setCommandSelections(nextCommands);
        setMaxCorrections(value.manifest.defaults.max_correction_cycles ?? 1);
      })
      .catch((error: unknown) => { if (active) { setPlan(null); setLoadingError(error instanceof Error ? error.message : "No se pudo validar el plan."); } });
    return () => { active = false; };
  }, [selectedProjectId, selectedPlanId]);

  const scopeErrors = useMemo(() => validateScopes(plan, scopes), [plan, scopes]);
  const budgetErrors = useMemo(() => validateBudget(fiveHours, "cinco horas").concat(validateBudget(weekly, "semanal")), [fiveHours, weekly]);
  const permissionErrors = useMemo(() => validatePermissions(roleInputs), [roleInputs]);
  const canPropose = Boolean(
    selectedProjectId && project && plan && review && !loadingProject && !scopeErrors.length && !budgetErrors.length && !permissionErrors.length
    && targetBranch.trim() && !branchIsProtected && allowCheckpoint
    && (branchMode === "continue" ? branches.includes(targetBranch.trim()) : !branches.includes(targetBranch.trim()))
    && (branchMode === "new" ? Boolean(baseRef.trim()) : true)
    && (!allowPublish || Boolean(remote && plan.manifest.git.auto_push))
    && Object.values(plan?.manifest.milestones ?? {}).length,
  );

  const makePolicy = (): ExecutionPolicy => {
    if (!plan) throw new Error("Selecciona un plan válido.");
    const milestones: ExecutionPolicy["milestones"] = {};
    const approved_command_ids: ExecutionPolicy["approved_command_ids"] = {};
    const role_permissions: ExecutionPolicy["role_permissions"] = {};
    for (const milestone of plan.manifest.milestones) {
      const input = scopes[milestone.id];
      milestones[milestone.id] = {
        implementer_paths: parsePathList(input?.implementer ?? ""),
        deliverables: parsePathList(input?.deliverables ?? ""),
        validator_evidence_paths: parsePathList(input?.evidence ?? ""),
      };
      approved_command_ids[milestone.id] = commandSelections[milestone.id] ?? [];
      role_permissions[milestone.id] = Object.fromEntries(roles.map((role) => {
        const permission = roleInputs[role];
        const roots = parsePathList(permission.roots);
        return [role, {
          approval_policy: "never",
          sandbox: permission.sandbox,
          network_access: permission.network,
          additional_roots: roots,
          explicit_full_access_authorization: permission.sandbox === "danger-full-access",
          explicit_network_authorization: permission.network,
          explicit_roots_authorization: roots.length > 0 && permission.confirmRoots,
        }];
      }));
    }
    return {
      milestones,
      approved_command_ids,
      role_permissions,
      allow_checkpoint_commits: allowCheckpoint,
      allow_publish: allowPublish,
      max_correction_cycles: maxCorrections,
    };
  };

  const reviewFingerprint = (policy: ExecutionPolicy, prep: Preparation, budget: BudgetProposal) => JSON.stringify({
    project_id: project?.id,
    project_name: project?.name,
    implementation_id: plan?.manifest.implementation.id,
    plan_hash: plan?.snapshot.plan_hash,
    configuration: { baseRef, targetBranch, branchMode, remote, scopes, commandSelections, roleInputs, fiveHours, weekly, allowCheckpoint, allowPublish, maxCorrections },
    policy,
    preparation: { id: prep.preparation_id, digest: prep.authorization_digest, base_ref: prep.base_ref, base_sha: prep.base_sha, target_branch: prep.target_branch, remote: prep.remote, worktree_path: prep.worktree_path },
    budget: { proposal_id: budget.proposal_id, digest: budget.digest, quota_snapshot_at: budget.quota_snapshot_at, windows: budget.windows },
  });

  const prepareProposal = async () => {
    if (!project || !plan || !review || !canPropose) return;
    setPreparing(true);
    setProposalError("");
    setPartialAuthorization(false);
    setPartialState(null);
    try {
      const policy = makePolicy();
      const nextExecutionId = `exec-${crypto.randomUUID()}`;
      const [prep, budget] = await Promise.all([
        proposePreparation(project.id, {
          snapshot_id: plan.snapshot.id,
          base_ref: branchMode === "continue" ? targetBranch : baseRef,
          target_branch: targetBranch.trim(),
          branch_mode: branchMode,
          remote: remote || null,
        }),
        proposeBudget({
          execution_id: nextExecutionId,
          project_id: project.id,
          plan_hash: plan.snapshot.plan_hash,
          five_hours: budgetRequest(fiveHours),
          weekly: budgetRequest(weekly),
        }),
      ]);
      setPreparation(prep);
      setBudgetProposal(budget);
      setExecutionId(nextExecutionId);
      setReviewedPolicy(policy);
      setReviewedSnapshot(reviewFingerprint(policy, prep, budget));
      setProposalOpen(true);
    } catch (error) {
      setProposalError(error instanceof Error ? error.message : "No se pudo preparar la propuesta.");
    } finally {
      setPreparing(false);
    }
  };

  const authorizeAll = async () => {
    if (!preparation || !budgetProposal || !plan || !project || !reviewedPolicy || !preparation.authorization_digest || authorizing || partialAuthorization) return;
    if (reviewFingerprint(makePolicy(), preparation, budgetProposal) !== reviewedSnapshot) {
      setProposalError("La configuración cambió desde la revisión. Vuelve a preparar y revisar la propuesta antes de autorizar.");
      setProposalOpen(false);
      setPreparation(null);
      setBudgetProposal(null);
      return;
    }
    setAuthorizing(true);
    setProposalError("");
    let executionCreated = false;
    try {
      await authorizePreparation(preparation.preparation_id, preparation.authorization_digest);
      const worktree = await createPreparationWorktree(preparation.preparation_id);
      await authorizeBudget(executionId, budgetProposal);
      const proposed = await proposeExecution({
        execution_id: executionId,
        project_id: project.id,
        snapshot_id: plan.snapshot.id,
        preparation_id: preparation.preparation_id,
        policy: reviewedPolicy,
      });
      executionCreated = true;
      await authorizeExecution(executionId, proposed.authorization.digest);
      await app.refresh();
      setProposalOpen(false);
      app.notify("Ejecución autorizada y preparada. El inicio live permanece bloqueado.", "success");
      app.navigate(`#/ejecucion/${encodeURIComponent(executionId)}`);
      void worktree;
    } catch (error) {
      setPartialAuthorization(true);
      const [prepState, budgetState, executionState] = await Promise.allSettled([
        fetchPreparation(preparation.preparation_id),
        fetchBudget(executionId),
        fetchExecution(executionId),
      ]);
      const partial = {
        preparation: prepState.status === "fulfilled" ? String(prepState.value.state) : "No consultable",
        budget: budgetState.status === "fulfilled" ? String(budgetState.value.status ?? "Registrado") : "No consultable",
        execution: executionState.status === "fulfilled" ? String(executionState.value.state) : "Aún no registrada",
      };
      setPartialState(partial);
      const suffix = executionCreated ? ` La ejecución ${executionId} puede consultarse en Historial.` : " Revisa los estados persistidos; no se repetirán fases ni efectos Git automáticamente.";
      setProposalError(`${error instanceof Error ? error.message : "La autorización quedó incompleta."}${suffix}`);
    } finally {
      setAuthorizing(false);
    }
  };

  return (
    <div className="view-stack">
      <SectionHeader eyebrow="CONFIGURACIÓN AUTORIZABLE" title="Nueva ejecución" description="Revisa el proyecto, define el ámbito y prepara una propuesta antes de autorizar cambios Git." action={<Button onClick={() => app.navigate("#/proyectos")}><ArrowLeft size={15} /> Proyectos</Button>} />
      {app.testEnvironment && <Notice tone="warning" title="Entorno aislado de simulación">La opción de inicio de protocolo solo se habilita en este entorno temporal. Usa repositorios y cuotas sintéticas.</Notice>}
      {loadingError && <Notice tone="error" title="No se pudo cargar el proyecto">{loadingError}</Notice>}
      {proposalError && <Notice tone={partialAuthorization ? "warning" : "error"} title={partialAuthorization ? "Autorización parcial; requiere revisión" : "No se pudo preparar la propuesta"}>{proposalError}</Notice>}

      <div className="wizard-layout">
        <div className="wizard-main">
          <Card className="wizard-section">
            <WizardHeading step="01" title="Proyecto y plan" subtitle="La importación solo valida contenido; aquí eliges la base y el destino." />
            <div className="form-grid two-columns">
              <Field label="Proyecto" required><select value={selectedProjectId} onChange={(event) => { setSelectedProjectId(event.target.value); setSelectedPlanId(""); setPlan(null); setReview(null); setPlans([]); setScopes({}); setCommandSelections({}); setLoadingProject(Boolean(event.target.value)); setLoadingError(""); }}><option value="">Seleccionar proyecto</option>{app.projects.filter((item) => !item.retired_at).map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></Field>
              <Field label="Plan importado" required><select value={selectedPlanId} onChange={(event) => { setSelectedPlanId(event.target.value); setPlan(null); setScopes({}); setCommandSelections({}); setLoadingError(""); }} disabled={!plans.length}><option value="">Seleccionar plan validado</option>{plans.map((item) => <option value={item.id} key={item.id}>{item.summary.title} · {shortSha(item.plan_hash)}</option>)}</select></Field>
              <Field label="Referencia base (rama o SHA)" required hint="Elige una rama local/remota o pega el SHA completo de un commit existente."><input list="base-references" value={baseRef} onChange={(event) => setBaseRef(event.target.value)} disabled={!review || branchMode === "continue"} placeholder="main o SHA completo" /><datalist id="base-references">{[...review?.git.local_branches ?? [], ...review?.git.remote_tracking_branches ?? []].map((item) => <option key={item} value={item} />)}</datalist></Field>
              <Field label="Modo de rama destino"><select value={branchMode} onChange={(event) => { setBranchMode(event.target.value as "new" | "continue"); setTargetBranch(""); }}><option value="new">Crear rama nueva</option><option value="continue">Continuar rama local</option></select></Field>
              <Field label={branchMode === "new" ? "Nueva rama de trabajo" : "Rama local existente"} required hint="main/master y ramas protegidas no pueden ser destinos."><input list={branchMode === "continue" ? "local-branches" : undefined} value={targetBranch} onChange={(event) => setTargetBranch(event.target.value)} placeholder="feat/mi-implementacion" /><datalist id="local-branches">{branches.map((item) => <option key={item} value={item} />)}</datalist>{branchIsProtected && <small className="field-error">La rama está protegida.</small>}</Field>
              <Field label="Remoto para publicación" hint="El remoto solo se consulta cuando preparas la propuesta."><select value={remote} onChange={(event) => setRemote(event.target.value)}><option value="">Sin publicación remota</option>{review?.git.remotes.map((item) => <option value={item.name} key={item.name} disabled={!item.push_compatible}>{item.name}{item.push_compatible ? "" : " · no compatible"}</option>)}</select></Field>
            </div>
            {review && <div className="review-strip"><GitBranch size={15} /><span>HEAD {shortSha(review.git.head_sha)} · {review.git.working_tree.clean ? "árbol limpio" : `${review.git.working_tree.changes.length} cambios pendientes`}</span><span className="review-worktree">Worktree nuevo en {app.settings?.worktree_root ?? "raíz configurada"}</span></div>}
            {branchMode === "continue" && <Notice tone="warning" title="Continuación explícita">El backend revalidará la identidad y el estado de la rama. No se descartan ni se limpian cambios automáticamente.</Notice>}
          </Card>

          {plan && <Card className="wizard-section">
            <WizardHeading step="02" title="Ámbitos y comandos" subtitle="Define por hito dónde puede escribir Implementer y qué evidencia inspecciona Validator." />
            <div className="scope-list">
              {plan.topological_order.map((id) => {
                const milestone = plan.manifest.milestones.find((item) => item.id === id);
                const value = scopes[id] ?? { implementer: "", deliverables: "", evidence: "" };
                if (!milestone) return null;
                return <div className="scope-milestone" key={id}>
                  <div className="scope-milestone-heading"><Badge tone="violet">{id}</Badge><div><strong>{milestone.title}</strong><small>Depende de: {milestone.depends_on.length ? milestone.depends_on.join(", ") : "ningún hito"}</small></div></div>
                  <div className="form-grid three-columns">
                    <Field label="Rutas de escritura" required hint="Rutas explícitas, una por línea."><textarea rows={2} value={value.implementer} onChange={(event) => updateScope(setScopes, id, "implementer", event.target.value)} placeholder="src/feature" /></Field>
                    <Field label="Entregables" required hint="Cada ruta debe quedar bajo una ruta de escritura."><textarea rows={2} value={value.deliverables} onChange={(event) => updateScope(setScopes, id, "deliverables", event.target.value)} placeholder="src/feature/module.py" /></Field>
                    <Field label="Evidencia de Validator" required hint="Usa tests/, test/, evidence/ o artifacts/."><textarea rows={2} value={value.evidence} onChange={(event) => updateScope(setScopes, id, "evidence", event.target.value)} placeholder="tests/evidence/feature.md" /></Field>
                  </div>
                  {scopeErrors.filter((item) => item.startsWith(`${id}:`)).map((item) => <small className="field-error" key={item}>{item.slice(id.length + 2)}</small>)}
                  <div className="command-approval"><strong>Comandos de validación</strong>{(milestone.validation?.commands ?? []).length ? milestone.validation?.commands?.map((command) => {
                    const checked = commandSelections[id]?.includes(command.id) ?? false;
                    return <label className="check-row" key={command.id}><input type="checkbox" checked={checked} disabled={command.required} onChange={() => toggleCommand(id, command.id, setCommandSelections)} /><span><b>{command.id}</b> · <code>{command.command}</code></span><Badge tone={command.required ? "warning" : "neutral"}>{command.required ? "Obligatorio" : "Opcional"}</Badge></label>;
                  }) : <p className="subtle-copy">Este hito no propone comandos.</p>}</div>
                </div>;
              })}
            </div>
          </Card>}

          {plan && <Card className="wizard-section">
            <WizardHeading step="03" title="Roles y permisos" subtitle="El perfil del plan determina esfuerzo; estos permisos quedan ligados a la autorización." />
            <div className="effort-note"><CheckCircle2 size={15} /> {plan.manifest.defaults.model} · esfuerzos por rol según el plan validado. La interfaz no eleva el máximo declarado.</div>
            <div className="permission-grid">
              {roles.map((role) => {
                const profile = app.agents?.roles[role];
                const input = roleInputs[role];
                const efforts = plan.manifest.defaults.reasoning[role];
                return <div className="permission-role" key={role}>
                  <div className="permission-role-heading"><strong>{roleTitles[role]}</strong><Badge>{profile?.default_sandbox ?? "perfil del plan"}</Badge></div>
                  <p>Esfuerzo: {efforts?.initial ?? "—"} inicial · {efforts?.max ?? "—"} máximo</p>
                  <Field label="Sandbox solicitado"><select value={input.sandbox} onChange={(event) => updateRole(setRoleInputs, role, { sandbox: event.target.value as RolePermission["sandbox"] })}><option value="read-only">Solo lectura</option><option value="workspace-write">Escritura en worktree</option><option value="danger-full-access">Full access</option></select></Field>
                  {input.sandbox === "danger-full-access" && <Notice tone="warning" title="Full access no es aislamiento">Esta opción requiere confirmación explícita y concede acceso amplio al sistema según el runtime.</Notice>}
                  <label className="check-row permission-check"><input type="checkbox" checked={input.network} disabled={input.sandbox !== "workspace-write"} onChange={(event) => updateRole(setRoleInputs, role, { network: event.target.checked })} /><span>Solicitar acceso de red</span></label>
                  <Field label="Raíces adicionales de escritura" hint="Hasta cuatro directorios absolutos existentes, sujetos a validación del backend."><input value={input.roots} disabled={input.sandbox !== "workspace-write"} onChange={(event) => updateRole(setRoleInputs, role, { roots: event.target.value })} placeholder="/ruta/autorizada" /></Field>
                  {parsePathList(input.roots).length > 0 && <label className="check-row permission-check"><input type="checkbox" checked={input.confirmRoots} onChange={(event) => updateRole(setRoleInputs, role, { confirmRoots: event.target.checked })} /><span>Confirmo estas raíces adicionales</span></label>}
                </div>;
              })}
            </div>
            {permissionErrors.length > 0 && <Notice tone="error" title="Revisa los permisos solicitados">{permissionErrors.join(" · ")}</Notice>}
          </Card>}

          {plan && <Card className="wizard-section">
            <WizardHeading step="04" title="Presupuesto y Git" subtitle="El ledger limita las ventanas de cinco horas y semanal con cuotas compartidas." />
            <div className="budget-setup-grid"><BudgetWindowEditor title="Ventana de cinco horas" value={fiveHours} onChange={setFiveHours} /> <BudgetWindowEditor title="Ventana semanal" value={weekly} onChange={setWeekly} /></div>
            <div className="budget-observed"><span>Disponible ahora</span><strong>5 horas: {app.quotas?.available && app.quotas.windows.five_hours ? `${app.quotas.windows.five_hours.remaining_percent.toFixed(1)}%` : "sin datos"}</strong><strong>Semanal: {app.quotas?.available && app.quotas.windows.weekly ? `${app.quotas.windows.weekly.remaining_percent.toFixed(1)}%` : "sin datos"}</strong><small>El presupuesto es compartido con otros usos de la cuenta; no existe un hard cap exacto por agente.</small></div>
            {budgetErrors.length > 0 && <Notice tone="error" title="Configuración de presupuesto inválida">{budgetErrors.join(" · ")}</Notice>}
            <div className="policy-options">
              <label className="check-row"><input type="checkbox" checked={allowCheckpoint} onChange={(event) => setAllowCheckpoint(event.target.checked)} /><span>Autorizo checkpoints locales por hito. Es obligatorio para ejecutar este plan.</span></label>
              <label className="check-row"><input type="checkbox" checked={allowPublish} disabled={!remote || !plan.manifest.git.auto_push} onChange={(event) => setAllowPublish(event.target.checked)} /><span>Autorizo push por hito validado{plan.manifest.git.auto_push ? "" : " (el plan no lo propone)"}.</span></label>
              <Field label="Ciclos máximos de corrección" hint="Límite derivado y acotado por el plan."><select value={maxCorrections} onChange={(event) => setMaxCorrections(Number(event.target.value))}>{[0, 1, 2].filter((value) => value <= (plan.manifest.defaults.max_correction_cycles ?? 2)).map((value) => <option key={value} value={value}>{value}</option>)}</select></Field>
            </div>
            {plan.manifest.git.auto_push && !remote && <Notice tone="warning" title="Push no disponible">El plan propone publicación, pero debes seleccionar un remoto compatible para autorizarla.</Notice>}
          </Card>}
        </div>

        <aside className="wizard-aside">
          <Card className="authorization-summary">
            <div className="summary-title"><LockKeyhole size={17} /><div><p className="eyebrow">RESUMEN</p><h2>Autorización</h2></div></div>
            {plan ? <>
              <dl className="summary-list"><div><dt>Proyecto</dt><dd>{project?.name ?? "—"}</dd></div><div><dt>Implementación</dt><dd>{plan.manifest.implementation.title}</dd></div><div><dt>Plan</dt><dd className="mono">{shortSha(plan.snapshot.plan_hash)}</dd></div><div><dt>Base y destino</dt><dd>{branchMode === "continue" ? targetBranch : `${baseRef || "—"} → ${targetBranch || "—"}`}</dd></div><div><dt>Hitos</dt><dd>{plan.manifest.milestones.length} · dependencias validadas</dd></div><div><dt>Permisos</dt><dd>{roles.map((role) => `${roleTitles[role]}: ${roleInputs[role].sandbox}`).join(" · ")}</dd></div><div><dt>Red y raíces</dt><dd>{roles.map((role) => `${roleTitles[role]} ${roleInputs[role].network ? "red" : "sin red"}${parsePathList(roleInputs[role].roots).length ? ` · ${parsePathList(roleInputs[role].roots).length} raíces` : ""}`).join(" · ")}</dd></div><div><dt>Checkpoint / push</dt><dd>{allowCheckpoint ? "local autorizado" : "pendiente"} / {allowPublish ? "autorizado por hito" : "no autorizado"}</dd></div></dl>
              {plan.manifest.git.auto_push && <Notice tone="warning" title="Publicación remota">Una autorización de push permite publicar checkpoints de hitos validados. Full access no representa aislamiento.</Notice>}
              {scopeErrors.length > 0 && <Notice tone="warning" title="Falta ámbito de escritura">Define rutas de escritura, entregables y evidencia para cada hito.</Notice>}
              {app.quotas?.available && <p className="summary-caption">Cuota observada {app.quotas.sampled_at ? new Date(app.quotas.sampled_at).toLocaleString("es-ES") : "sin marca temporal"}.</p>}
            </> : <div className="compact-empty">Selecciona proyecto y plan para revisar la configuración.</div>}
            <Button className="summary-submit" variant="primary" disabled={!canPropose || preparing} onClick={() => void prepareProposal()}>{preparing ? "Preparando…" : "Revisar propuesta"}<ChevronRight size={15} /></Button>
            {!allowCheckpoint && <small className="field-hint">Autoriza expresamente el checkpoint por hito para continuar.</small>}
            {branchIsProtected && <small className="field-error">Selecciona otra rama destino.</small>}
          </Card>
        </aside>
      </div>

      <Modal open={proposalOpen} title="Revisa la autorización completa" description="La confirmación crea el worktree autorizado y registra las autorizaciones vinculadas a estos digests." onClose={() => !authorizing && setProposalOpen(false)} wide>
        {preparation && budgetProposal && plan && <div className="authorization-review">
          <Notice tone="warning" title="Una confirmación, efectos Git controlados">El backend vuelve a validar proyecto, plan, referencia, cuotas, permisos y política. Si una fase falla, no se reintenta automáticamente.</Notice>
          <div className="review-grid"><div><strong>Proyecto</strong><span>{project?.name} · {project?.id}</span></div><div><strong>Plan</strong><span>{plan.manifest.implementation.title} · formato {plan.manifest.schema_version}</span><code>{plan.snapshot.plan_hash}</code></div><div><strong>Rama y base</strong><span>{preparation.base_ref} · SHA {preparation.base_sha}</span><strong>Rama destino</strong><span>{preparation.target_branch} · remoto {preparation.remote ?? "ninguno"}</span><code>{preparation.worktree_path}</code></div><div><strong>Política Git</strong><span>Checkpoint: {allowCheckpoint ? "autorizado por hito" : "no autorizado"} · push: {allowPublish ? `autorizado a ${remote} por hito` : "no autorizado"}</span><small>Plan: commit por hito {plan.manifest.git.commit_per_milestone ? "sí" : "no"} · push propuesto {plan.manifest.git.auto_push ? "sí" : "no"} · merge automático prohibido.</small></div><div><strong>Controles de continuidad</strong><span>Máximo de ciclos de corrección: {maxCorrections}. Inicio live bloqueado.</span></div></div>
          <AuthorizationReviewDetails plan={plan} preparation={preparation} budget={budgetProposal} scopes={scopes} commandSelections={commandSelections} roleInputs={roleInputs} policy={reviewedPolicy} fiveHours={fiveHours} weekly={weekly} />
          {partialState && <details className="authorization-review-details" open><summary>Autorización parcial: estado recuperable</summary><dl className="summary-list"><div><dt>Preparación</dt><dd>{partialState.preparation} · {preparation.preparation_id} · digest {preparation.authorization_digest}</dd></div><div><dt>Presupuesto</dt><dd>{partialState.budget} · propuesta {budgetProposal.proposal_id}</dd></div><div><dt>Ejecución</dt><dd>{partialState.execution} · {executionId}</dd></div></dl><p>No se repiten llamadas con efectos. Consulta estos identificadores y reconcilia el estado antes de continuar.</p></details>}
          {roles.some((role) => roleInputs[role].sandbox === "danger-full-access") && <Notice tone="warning" title="Full access concede acceso amplio">El perfil no es sandbox ni aislamiento. Comprueba los permisos del sistema operativo y el contenido del worktree.</Notice>}
          <div className="modal-actions"><Button onClick={() => setProposalOpen(false)} disabled={authorizing}>Volver</Button><Button variant="primary" onClick={() => void authorizeAll()} disabled={authorizing || partialAuthorization}>{authorizing ? "Aplicando autorización…" : "Autorizar configuración"}</Button></div>
        </div>}
      </Modal>
      {loadingProject && <Loading label="Leyendo ramas, worktrees y planes del proyecto" />}
    </div>
  );
}

function WizardHeading({ step, title, subtitle }: { step: string; title: string; subtitle: string }) {
  return <div className="wizard-heading"><span>{step}</span><div><h2>{title}</h2><p>{subtitle}</p></div></div>;
}

function BudgetWindowEditor({ title, value, onChange }: { title: string; value: BudgetInput; onChange: (value: BudgetInput) => void }) {
  return <div className="budget-window-editor"><h3>{title}</h3><Field label="Modalidad"><select value={value.mode} onChange={(event) => onChange({ ...value, mode: event.target.value as BudgetInput["mode"] })}><option value="additional">Puntos adicionales</option><option value="all">Toda la cuota ordinaria disponible</option></select></Field>
    {value.mode === "additional" && <Field label="Puntos porcentuales" required><input type="number" min="0" max="100" step="0.5" value={value.points} onChange={(event) => onChange({ ...value, points: event.target.value })} /></Field>}
    <div className="form-grid two-columns"><Field label="Margen preventivo (pp)" required><input type="number" min="0" max="100" step="0.5" value={value.margin} onChange={(event) => onChange({ ...value, margin: event.target.value })} /></Field><Field label="Reserva mínima restante (pp)"><input type="number" min="0" max="100" step="0.5" value={value.minimum} onChange={(event) => onChange({ ...value, minimum: event.target.value })} /></Field></div>
  </div>;
}

function budgetRequest(input: BudgetInput): BudgetWindowConfig {
  return { mode: input.mode, limit_points: input.mode === "additional" ? Number(input.points) : null, margin_points: Number(input.margin), minimum_remaining_points: input.minimum === "" ? null : Number(input.minimum) };
}

function validateBudget(input: BudgetInput, label: string) {
  const errors: string[] = [];
  for (const [name, raw] of [["margen", input.margin], ["reserva mínima", input.minimum], ["puntos", input.points]] as const) {
    if (name === "puntos" && input.mode === "all") continue;
    if (raw === "" && name === "reserva mínima") continue;
    const number = Number(raw);
    if (!Number.isFinite(number) || number < 0 || number > 100) errors.push(`La ${name} de la ventana ${label} debe estar entre 0 y 100 pp.`);
  }
  return errors;
}

function validateScopes(plan: PlanDetails | null, scopes: Record<string, ScopeInput>) {
  if (!plan) return [];
  const errors: string[] = [];
  for (const milestone of plan.manifest.milestones) {
    const input = scopes[milestone.id];
    const roots = parsePathList(input?.implementer ?? "");
    const deliverables = parsePathList(input?.deliverables ?? "");
    const evidence = parsePathList(input?.evidence ?? "");
    const prefix = `${milestone.id}:`;
    if (!roots.length) errors.push(`${prefix}define al menos una ruta de escritura.`);
    if (!deliverables.length) errors.push(`${prefix}define al menos un entregable.`);
    if (!evidence.length) errors.push(`${prefix}define evidencia independiente para Validator.`);
    if (deliverables.some((path) => !roots.some((root) => path === root || path.startsWith(`${root.replace(/\/$/, "")}/`)))) errors.push(`${prefix}cada entregable debe quedar bajo una ruta de escritura.`);
    if (evidence.some((path) => !/^(tests|test|evidence|artifacts)\//i.test(path))) errors.push(`${prefix}la evidencia debe permanecer bajo tests/, test/, evidence/ o artifacts/.`);
    if ([...roots, ...deliverables, ...evidence].some((path) => path.startsWith("/") || path.split("/").includes("..") || path.includes("\\"))) errors.push(`${prefix}usa rutas relativas seguras dentro del worktree.`);
  }
  return errors;
}

function validatePermissions(inputs: Record<RoleName, RoleInput>) {
  const errors: string[] = [];
  for (const role of roles) {
    const input = inputs[role];
    const roots = parsePathList(input.roots);
    if (roots.length > 4) errors.push(`${roleTitles[role]} admite hasta cuatro raíces adicionales.`);
    if (roots.length && !input.confirmRoots) errors.push(`${roleTitles[role]} requiere confirmar las raíces adicionales.`);
    if (input.sandbox !== "workspace-write" && (input.network || roots.length)) errors.push(`${roleTitles[role]} no puede combinar este sandbox con red o raíces adicionales.`);
    if (input.sandbox === "danger-full-access" && (input.network || roots.length)) errors.push(`${roleTitles[role]} con Full access no admite overrides de red/raíces separados.`);
  }
  return errors;
}

function updateScope(setter: React.Dispatch<React.SetStateAction<Record<string, ScopeInput>>>, id: string, key: keyof ScopeInput, value: string) {
  setter((current) => ({ ...current, [id]: { ...(current[id] ?? { implementer: "", deliverables: "", evidence: "" }), [key]: value } }));
}

function updateRole(setter: React.Dispatch<React.SetStateAction<Record<RoleName, RoleInput>>>, role: RoleName, value: Partial<RoleInput>) {
  setter((current) => ({ ...current, [role]: { ...current[role], ...value } }));
}

function toggleCommand(id: string, command: string, setter: React.Dispatch<React.SetStateAction<Record<string, string[]>>>) {
  setter((current) => {
    const selected = current[id] ?? [];
    return { ...current, [id]: selected.includes(command) ? selected.filter((item) => item !== command) : [...selected, command] };
  });
}

function AuthorizationReviewDetails({
  plan,
  preparation,
  budget,
  scopes,
  commandSelections,
  roleInputs,
  policy,
  fiveHours,
  weekly,
}: {
  plan: PlanDetails;
  preparation: Preparation;
  budget: BudgetProposal;
  scopes: Record<string, ScopeInput>;
  commandSelections: Record<string, string[]>;
  roleInputs: Record<RoleName, RoleInput>;
  policy: ExecutionPolicy | null;
  fiveHours: BudgetInput;
  weekly: BudgetInput;
}) {
  const budgetValues = [
    { label: "Ventana de cinco horas", proposal: budget.windows.five_hours, input: fiveHours },
    { label: "Ventana semanal", proposal: budget.windows.weekly, input: weekly },
  ];
  return <section className="authorization-review-details">
    <h3>Valores de autorización por hito</h3>
    <p>Snapshot de cuota: {new Date(budget.quota_snapshot_at).toLocaleString("es-ES")}. Se conserva el baseline y sus reinicios.</p>
    {budgetValues.map(({ label, proposal, input }) => <details key={label} open>
      <summary>{label}: {input.mode === "all" ? "toda la cuota ordinaria disponible" : `+${proposal.authorized_points} pp adicionales`}</summary>
      <div className="review-grid"><div><strong>Baseline consumido</strong><span>{proposal.baseline_used_percent}%</span></div><div><strong>Margen preventivo</strong><span>{proposal.margin_points} pp</span></div><div><strong>Reserva mínima</strong><span>{proposal.minimum_remaining_points ?? "sin mínimo"} pp</span></div><div><strong>Umbral de parada</strong><span>{proposal.stop_increment_points} pp de incremento</span></div><div><strong>Reinicio de baseline</strong><span>{new Date(proposal.baseline_resets_at).toLocaleString("es-ES")}</span></div></div>
    </details>)}
    {plan.manifest.milestones.map((milestone) => <details key={milestone.id}>
      <summary>{milestone.id} · {milestone.title} · depende de {milestone.depends_on.length ? milestone.depends_on.join(", ") : "ninguno"}</summary>
      <div className="review-grid">
        <div><strong>Escritura de Implementer</strong><span>{parsePathList(scopes[milestone.id]?.implementer ?? "").join(", ") || "ninguna"}</span></div>
        <div><strong>Entregables</strong><span>{parsePathList(scopes[milestone.id]?.deliverables ?? "").join(", ") || "ninguno"}</span></div>
        <div><strong>Evidencias de Validator</strong><span>{parsePathList(scopes[milestone.id]?.evidence ?? "").join(", ") || "ninguna"}</span></div>
        <div><strong>Evidencias propuestas por el plan</strong><pre>{JSON.stringify(milestone.evidence ?? {}, null, 2)}</pre></div>
        {roles.map((role) => {
          const permission = policy?.role_permissions[milestone.id]?.[role];
          const effort = milestone.reasoning?.[role] ?? plan.manifest.defaults.reasoning[role];
          return <div key={role}><strong>{roleTitles[role]} · {effort?.initial} inicial / {effort?.max} máximo</strong><span>Sandbox {permission?.sandbox ?? roleInputs[role].sandbox} · red {permission?.network_access ? "autorizada" : "deshabilitada"} · raíces {(permission?.additional_roots ?? []).join(", ") || "ninguna"}</span><small>{permission?.explicit_full_access_authorization ? "Full access autorizado explícitamente; no es aislamiento." : "Full access no autorizado."}</small></div>;
        })}
        <div className="review-command-list"><strong>Comandos autorizados y límites</strong>{(milestone.validation?.commands ?? []).map((command) => <div key={command.id}><Badge tone={commandSelections[milestone.id]?.includes(command.id) ? "success" : "neutral"}>{commandSelections[milestone.id]?.includes(command.id) ? "Autorizado" : "No autorizado"}</Badge><code>{command.command}</code><span>cwd {command.cwd} · límite {command.timeout_seconds}s · {command.required ? "obligatorio" : "opcional"}</span></div>)}</div>
      </div>
    </details>)}
    <div className="review-grid"><div><strong>Identidad de preparación</strong><span>{preparation.preparation_id} · digest {preparation.authorization_digest}</span></div><div><strong>Autorización de presupuesto</strong><span>{budget.proposal_id} · digest {budget.digest}</span></div></div>
  </section>;
}
