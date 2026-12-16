import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, InputHTMLAttributes } from "react";
import {
  AlertTriangle,
  Archive,
  ArrowUpRight,
  Check,
  CircleAlert,
  FileArchive,
  FolderOpen,
  GitBranch,
  HardDrive,
  PackageOpen,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
  Upload,
  Workflow,
} from "lucide-react";
import { api, ApiRequestError, fetchPlanDetails, fetchPlans, fetchProjectReview } from "../api";
import type { GitReview, PlanDetails, PlanSummary, Project } from "../api/types";
import { useAppState } from "../AppState";
import { formatDate, shortSha } from "../lib/format";
import { Badge, Button, Card, EmptyState, Field, Loading, Modal, Notice, SectionHeader } from "../components/ui";

export function ProjectsView() {
  const app = useAppState();
  const initialId = new URLSearchParams(window.location.hash.split("?", 2)[1] ?? "").get("project");
  const [selectedId, setSelectedId] = useState(initialId);
  const [review, setReview] = useState<GitReview | null>(null);
  const [plans, setPlans] = useState<PlanSummary[]>([]);
  const [selectedPlan, setSelectedPlan] = useState<PlanDetails | null>(null);
  const [registerPath, setRegisterPath] = useState("");
  const [registerName, setRegisterName] = useState("");
  const [registering, setRegistering] = useState(false);
  const [loadingProject, setLoadingProject] = useState(Boolean(initialId));
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importIssues, setImportIssues] = useState<unknown[]>([]);
  const [metadataEditing, setMetadataEditing] = useState(false);
  const [metadataName, setMetadataName] = useState("");
  const [metadataDescription, setMetadataDescription] = useState("");
  const [savingMetadata, setSavingMetadata] = useState(false);
  const [retireOpen, setRetireOpen] = useState(false);
  const [retiring, setRetiring] = useState(false);
  const zipInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const directoryAttributes = { webkitdirectory: "", directory: "" } as unknown as InputHTMLAttributes<HTMLInputElement>;
  const selectedProject = useMemo(() => app.projects.find((item) => item.id === selectedId) ?? null, [app.projects, selectedId]);

  const loadProject = async (projectId: string) => {
    try {
      const [gitReview, planResult] = await Promise.all([fetchProjectReview(projectId), fetchPlans(projectId)]);
      setReview(gitReview);
      setPlans(planResult.plans);
      setSelectedPlan(null);
      setMetadataName(gitReview.project?.name ?? "");
      setMetadataDescription(gitReview.project?.description ?? "");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo consultar el repositorio.");
      setReview(null);
      setPlans([]);
    } finally {
      setLoadingProject(false);
    }
  };

  useEffect(() => {
    let active = true;
    if (!selectedId) return;
    Promise.all([fetchProjectReview(selectedId), fetchPlans(selectedId)])
      .then(([gitReview, planResult]) => {
        if (!active) return;
        setReview(gitReview);
        setPlans(planResult.plans);
        setSelectedPlan(null);
        setMetadataName(gitReview.project?.name ?? "");
        setMetadataDescription(gitReview.project?.description ?? "");
      })
      .catch((caught: unknown) => {
        if (!active) return;
        setError(caught instanceof Error ? caught.message : "No se pudo consultar el repositorio.");
        setReview(null);
        setPlans([]);
      })
      .finally(() => { if (active) setLoadingProject(false); });
    return () => { active = false; };
  }, [selectedId]);

  const registerProject = async (event: FormEvent) => {
    event.preventDefault();
    if (!registerPath.trim()) return;
    setRegistering(true);
    setError(null);
    try {
      const created = await api.post<Project>("/api/v1/projects", {
        path: registerPath.trim(),
        name: registerName.trim() || null,
        description: "",
      });
      await app.refresh();
      setRegisterPath("");
      setRegisterName("");
      setLoadingProject(true);
      setSelectedId(created.id);
      app.notify("Repositorio registrado sin mover ni modificar sus archivos.", "success");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo registrar el repositorio.");
    } finally {
      setRegistering(false);
    }
  };

  const openPlan = async (plan: PlanSummary) => {
    if (!selectedId) return;
    setError(null);
    try {
      setSelectedPlan(await fetchPlanDetails(selectedId, plan.id));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo abrir la validación del plan.");
    }
  };

  const importZip = async (file?: File) => {
    if (!selectedId || !file) return;
    setImporting(true);
    setError(null);
    setImportIssues([]);
    try {
      const result = await api.uploadArchive(selectedId, file);
      const nextPlans = await fetchPlans(selectedId);
      setPlans(nextPlans.plans);
      const details = await fetchPlanDetails(selectedId, result.id);
      setSelectedPlan(details);
      app.notify("Plan importado y validado. No se ejecutaron comandos ni se creó una rama.", "success");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo validar el plan.");
      if (caught instanceof ApiRequestError) setImportIssues(caught.issues);
    } finally {
      setImporting(false);
      if (zipInput.current) zipInput.current.value = "";
    }
  };

  const importFolder = async (files?: FileList | null) => {
    if (!selectedId || !files?.length) return;
    setImporting(true);
    setError(null);
    setImportIssues([]);
    try {
      const result = await api.uploadFolder(selectedId, files);
      const nextPlans = await fetchPlans(selectedId);
      setPlans(nextPlans.plans);
      setSelectedPlan(await fetchPlanDetails(selectedId, result.id));
      app.notify("Carpeta validada e importada. No se ejecutaron comandos ni se creó una rama.", "success");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo validar la carpeta del plan.");
      if (caught instanceof ApiRequestError) setImportIssues(caught.issues);
    } finally {
      setImporting(false);
      if (folderInput.current) folderInput.current.value = "";
    }
  };

  const saveMetadata = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedId) return;
    setSavingMetadata(true);
    try {
      await api.patch(`/api/v1/projects/${encodeURIComponent(selectedId)}`, {
        name: metadataName,
        description: metadataDescription,
      });
      await app.refresh();
      setLoadingProject(true);
      await loadProject(selectedId);
      setMetadataEditing(false);
      app.notify("Metadatos actualizados.", "success");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudieron guardar los metadatos.");
    } finally {
      setSavingMetadata(false);
    }
  };

  const retireProject = async () => {
    if (!selectedId) return;
    setRetiring(true);
    try {
      await api.delete(`/api/v1/projects/${encodeURIComponent(selectedId)}`);
      await app.refresh();
      setSelectedId(null);
      setLoadingProject(false);
      setReview(null);
      setPlans([]);
      setRetireOpen(false);
      app.notify("Registro retirado. Los archivos del repositorio permanecen intactos.", "success");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo retirar el registro.");
    } finally {
      setRetiring(false);
    }
  };

  return (
    <div className="view-stack">
      <SectionHeader
        eyebrow="REPOSITORIOS Y PLANES"
        title="Proyectos"
        description="Registra repositorios locales, revisa su estado e importa planes versionados."
        action={selectedProject && plans.length > 0 ? (
          <Button variant="primary" onClick={() => app.navigate(`#/nueva?project=${encodeURIComponent(selectedProject.id)}`)}>
            <Workflow size={15} /> Preparar ejecución
          </Button>
        ) : undefined}
      />

      {error && <Notice tone="error" title="No se pudo completar la operación">{error}</Notice>}
      {importIssues.length > 0 && <ImportIssues issues={importIssues} />}

      <div className="project-workspace-grid">
        <div className="project-list-column">
          <Card className="register-card">
            <div className="panel-title-row"><div className="panel-title-icon"><FolderOpen size={16} /></div><div><h2>Registrar repositorio</h2><p>El checkout habitual no se mueve ni se modifica.</p></div></div>
            <form className="register-form" onSubmit={(event) => void registerProject(event)}>
              <Field label="Ruta local del repositorio" required hint="Introduce la ruta absoluta; la app valida que exista y sea un repositorio Git.">
                <input value={registerPath} onChange={(event) => setRegisterPath(event.target.value)} placeholder="/home/mario/Proyectos/mi-repo" aria-label="Ruta local del repositorio" required />
              </Field>
              <Field label="Nombre visible"><input value={registerName} onChange={(event) => setRegisterName(event.target.value)} placeholder="Se usa el nombre de la carpeta" aria-label="Nombre visible" /></Field>
              <Button variant="primary" type="submit" disabled={registering || !registerPath.trim()}>
                {registering ? <RefreshCw size={15} className="spin" /> : <Plus size={15} />}
                {registering ? "Registrando…" : "Añadir proyecto"}
              </Button>
            </form>
          </Card>

          <Card className="project-list-card">
            <div className="card-heading-row"><div><p className="eyebrow">REGISTRO LOCAL</p><h2>Proyectos <span className="count-pill">{app.projects.length}</span></h2></div></div>
            {app.projects.length ? (
              <div className="project-list">
                {app.projects.map((project) => (
                  <button
                    type="button"
                    key={project.id}
                    className={`project-list-item ${selectedId === project.id ? "project-list-item-active" : ""}`}
                    onClick={() => {
                      setLoadingProject(true);
                      setReview(null);
                      setPlans([]);
                      setSelectedPlan(null);
                      setError(null);
                      setSelectedId(project.id);
                      if (selectedId === project.id) void loadProject(project.id);
                    }}
                  >
                    <span className="project-mark"><GitBranch size={16} /></span>
                    <span className="project-list-copy"><strong>{project.name}</strong><small>{project.checkout_root}</small></span>
                    <ArrowUpRight size={14} />
                  </button>
                ))}
              </div>
            ) : (
              <div className="compact-empty"><span>Registra un repositorio para consultar Git e importar un plan.</span></div>
            )}
          </Card>
        </div>

        <div className="project-detail-column">
          {!selectedId ? (
            <Card className="project-placeholder"><EmptyState icon={<HardDrive size={19} />} title="Selecciona un proyecto" message="La revisión de Git, las ramas, los worktrees y los planes aparecerán aquí." /></Card>
          ) : loadingProject ? (
            <Card className="project-placeholder"><Loading label="Consultando repositorio y planes" /></Card>
          ) : review && selectedProject ? (
            <>
              <ProjectOverview
                project={selectedProject}
                review={review}
                plans={plans}
                metadataEditing={metadataEditing}
                metadataName={metadataName}
                metadataDescription={metadataDescription}
                onEdit={() => setMetadataEditing(true)}
                onCancelEdit={() => setMetadataEditing(false)}
                onNameChange={setMetadataName}
                onDescriptionChange={setMetadataDescription}
                onSave={saveMetadata}
                saving={savingMetadata}
                onRetire={() => setRetireOpen(true)}
                onRefresh={() => { setLoadingProject(true); setError(null); void loadProject(selectedProject.id); }}
              />
              <PlansPanel
                plans={plans}
                selectedPlan={selectedPlan}
                importing={importing}
                onImportZip={() => zipInput.current?.click()}
                onImportFolder={() => folderInput.current?.click()}
                onOpenPlan={openPlan}
                onPrepare={() => app.navigate(`#/nueva?project=${encodeURIComponent(selectedProject.id)}${selectedPlan ? `&plan=${encodeURIComponent(selectedPlan.snapshot.id)}` : ""}`)}
              />
              <input ref={zipInput} className="visually-hidden" type="file" accept=".zip,application/zip" aria-label="Seleccionar plan ZIP" onChange={(event) => void importZip(event.currentTarget.files?.[0])} />
              <input ref={folderInput} className="visually-hidden" type="file" multiple aria-label="Seleccionar carpeta de plan" onChange={(event) => void importFolder(event.currentTarget.files)} {...directoryAttributes} />
            </>
          ) : (
            <Card className="project-placeholder"><EmptyState title="No se pudo cargar el proyecto" message="Actualiza la lista o vuelve a seleccionarlo." /></Card>
          )}
        </div>
      </div>

      <Modal open={retireOpen} title="Retirar registro del proyecto" description="Esta operación solo quita Agent Studio del registro local." onClose={() => setRetireOpen(false)}>
        <Notice tone="warning" title="Los archivos no se borran">El checkout, las ramas, worktrees y planes permanecen en disco. Puedes volver a registrar la misma ruta más adelante.</Notice>
        <div className="modal-actions"><Button onClick={() => setRetireOpen(false)}>Cancelar</Button><Button variant="danger" disabled={retiring} onClick={() => void retireProject()}><Trash2 size={15} /> {retiring ? "Retirando…" : "Retirar registro"}</Button></div>
      </Modal>
    </div>
  );
}

function ProjectOverview({
  project,
  review,
  plans,
  metadataEditing,
  metadataName,
  metadataDescription,
  onEdit,
  onCancelEdit,
  onNameChange,
  onDescriptionChange,
  onSave,
  saving,
  onRetire,
  onRefresh,
}: {
  project: Project;
  review: GitReview;
  plans: PlanSummary[];
  metadataEditing: boolean;
  metadataName: string;
  metadataDescription: string;
  onEdit: () => void;
  onCancelEdit: () => void;
  onNameChange: (value: string) => void;
  onDescriptionChange: (value: string) => void;
  onSave: (event: FormEvent) => void;
  saving: boolean;
  onRetire: () => void;
  onRefresh: () => void;
}) {
  const git = review.git;
  return (
    <Card className="project-overview-card">
      <div className="project-overview-heading">
        <div className="project-overview-name"><span className="project-mark project-mark-large"><GitBranch size={18} /></span><div>
          {metadataEditing ? (
            <form className="metadata-edit-form" onSubmit={onSave}>
              <input value={metadataName} onChange={(event) => onNameChange(event.target.value)} aria-label="Nombre del proyecto" required />
              <textarea value={metadataDescription} onChange={(event) => onDescriptionChange(event.target.value)} aria-label="Descripción del proyecto" rows={2} />
              <div className="inline-actions"><Button variant="primary" size="small" type="submit" disabled={saving}><Check size={14} /> Guardar</Button><Button size="small" onClick={onCancelEdit}>Cancelar</Button></div>
            </form>
          ) : <><h2>{project.name}</h2><p>{project.description || "Sin descripción"}</p></>}
        </div></div>
        <div className="project-overview-actions">
          <Button size="small" onClick={onRefresh} aria-label="Actualizar revisión Git"><RefreshCw size={14} /></Button>
          <Button size="small" onClick={onEdit}><Pencil size={14} /> Editar</Button>
          <Button size="small" variant="ghost" onClick={onRetire}><Trash2 size={14} /> Retirar</Button>
        </div>
      </div>
      <div className="project-path-row"><HardDrive size={14} /><code>{project.checkout_root}</code><Badge tone="neutral">{project.linked_worktree ? "Worktree enlazado" : "Checkout principal"}</Badge></div>
      <div className="project-git-summary">
        <div><span>Rama activa</span><strong><GitBranch size={14} /> {git.current_branch ?? "HEAD separado"}</strong></div>
        <div><span>HEAD</span><strong className="mono">{shortSha(git.head_sha)}</strong></div>
        <div><span>Árbol</span><strong>{git.working_tree.clean ? <Badge tone="success">Limpio</Badge> : <Badge tone="warning">{git.working_tree.changes.length} cambios</Badge>}</strong></div>
        <div><span>Remotos</span><strong>{git.remotes.length ? git.remotes.map((item) => item.name).join(", ") : "Sin remotos"}</strong></div>
      </div>
      <details className="git-details">
        <summary>Ramas, remotos y worktrees <span>{git.local_branches.length} ramas · {git.worktrees.length} worktrees</span></summary>
        <div className="git-details-grid">
          <div><h3>Ramas locales</h3>{git.local_branches.map((branch) => <code key={branch}>{branch}</code>)}</div>
          <div><h3>Seguimiento remoto</h3>{git.remote_tracking_branches.length ? git.remote_tracking_branches.map((branch) => <code key={branch}>{branch}</code>) : <small>No hay referencias remotas locales.</small>}</div>
          <div><h3>Remotos</h3>{git.remotes.map((remote) => <code key={remote.name}>{remote.name} · push {remote.push_compatible ? "compatible" : "no confirmado"}</code>)}</div>
          <div><h3>Worktrees</h3>{git.worktrees.map((worktree) => <code key={worktree.path}>{worktree.branch ?? "sin rama"} · {worktree.path}</code>)}</div>
        </div>
      </details>
      {!git.working_tree.clean && <div className="project-changes-note"><AlertTriangle size={14} /> El checkout tiene cambios pendientes. Agent Studio conserva este árbol; la preparación revisará las condiciones de Git.</div>}
      <div className="plans-summary"><PackageOpen size={14} /> {plans.length} planes importados <span>·</span> actualizado {formatDate(project.updated_at)}</div>
    </Card>
  );
}

function PlansPanel({
  plans,
  selectedPlan,
  importing,
  onImportZip,
  onImportFolder,
  onOpenPlan,
  onPrepare,
}: {
  plans: PlanSummary[];
  selectedPlan: PlanDetails | null;
  importing: boolean;
  onImportZip: () => void;
  onImportFolder: () => void;
  onOpenPlan: (plan: PlanSummary) => void;
  onPrepare: () => void;
}) {
  return (
    <Card className="plans-card">
      <div className="card-heading-row">
        <div><p className="eyebrow">PLANES IMPORTADOS</p><h2>Planes <span className="count-pill">{plans.length}</span></h2></div>
        <div className="inline-actions">
          <Button size="small" onClick={onImportFolder} disabled={importing}><FolderOpen size={14} /> Carpeta</Button>
          <Button size="small" variant="primary" onClick={onImportZip} disabled={importing}><Upload size={14} /> ZIP</Button>
        </div>
      </div>
      <p className="subtle-copy plan-import-note">La importación valida estructura, dependencias, referencias y comandos. No ejecuta comandos ni crea ramas.</p>
      {importing && <Loading label="Validando el plan localmente" />}
      {plans.length ? (
        <div className="plan-list">
          {plans.map((plan) => (
            <button type="button" className={`plan-list-item ${selectedPlan?.snapshot.id === plan.id ? "plan-list-item-active" : ""}`} key={plan.id} onClick={() => onOpenPlan(plan)}>
              <span className="plan-list-icon"><Archive size={16} /></span>
              <span className="plan-list-copy"><strong>{plan.summary.title}</strong><small>{plan.summary.implementation_id} · {plan.summary.milestone_count} hitos · {plan.source_name}</small></span>
              <span className="plan-hash mono">{shortSha(plan.plan_hash)}</span>
              <ArrowUpRight size={14} />
            </button>
          ))}
        </div>
      ) : !importing ? (
        <EmptyState icon={<FileArchive size={18} />} title="Todavía no hay planes" message="Importa un ZIP o una carpeta. La vista previa muestra el contenido validado antes de autorizar una ejecución." />
      ) : null}
      {selectedPlan && <PlanValidation plan={selectedPlan} onPrepare={onPrepare} />}
    </Card>
  );
}

function PlanValidation({ plan, onPrepare }: { plan: PlanDetails; onPrepare: () => void }) {
  const manifest = plan.manifest;
  return (
    <div className="plan-validation">
      <div className="plan-validation-heading">
        <div><p className="eyebrow">VALIDACIÓN DEL SNAPSHOT</p><h3>{manifest.implementation.title}</h3><span>{manifest.implementation.description ?? ""}</span></div>
        <Badge tone="success"><Check size={12} /> Validado</Badge>
      </div>
      <div className="plan-validation-meta"><span>Formato {manifest.schema_version}</span><code>{plan.snapshot.plan_hash}</code><span>{plan.topological_order.length} hitos · dependencias verificadas</span></div>
      <div className="plan-milestone-list">
        {plan.topological_order.map((id) => {
          const item = manifest.milestones.find((milestone) => milestone.id === id);
          if (!item) return null;
          const commands = item.validation?.commands ?? [];
          return (
            <div className="plan-milestone" key={id}>
              <span className="milestone-index">{id}</span>
              <div className="plan-milestone-main"><strong>{item.title}</strong><small>Spec: {item.specification}</small>
                <div className="plan-milestone-details"><span>Depende de: {item.depends_on.length ? item.depends_on.join(", ") : "ninguno"}</span><span>{commands.length} comandos de validación</span><span>{item.references?.length ?? 0} referencias · evidencias {item.evidence ? "propuestas" : "no definidas"}</span></div>
                {commands.map((command) => <code className="plan-command" key={command.id}>{command.required ? "Obligatorio" : "Opcional"} · {command.id} · {command.command}</code>)}
              </div>
            </div>
          );
        })}
      </div>
      <div className="plan-validation-footer"><span><CircleAlert size={14} /> Los comandos requieren autorización explícita en la preparación.</span><Button variant="primary" size="small" onClick={onPrepare}>Configurar ejecución <ArrowUpRight size={14} /></Button></div>
    </div>
  );
}

function ImportIssues({ issues }: { issues: unknown[] }) {
  return (
    <Notice tone="warning" title="El backend encontró problemas de validación">
      <ul className="import-issues">{issues.slice(0, 8).map((issue, index) => <li key={index}>{typeof issue === "string" ? issue : JSON.stringify(issue)}</li>)}</ul>
    </Notice>
  );
}
