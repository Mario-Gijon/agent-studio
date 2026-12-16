import { useEffect, useRef, useState } from "react";
import { Download, Eye, FileText, Image as ImageIcon, RefreshCw } from "lucide-react";
import {
  exportExecutionResults,
  fetchExecution,
  fetchResultArtifact,
  fetchResultManifest,
  fetchResultReport,
  uploadExecutionEvidence,
} from "../api";
import type { ResultManifest } from "../api/types";
import { formatDate } from "../lib/format";
import { Badge, Button, Card, Loading, Modal, Notice } from "./ui";

type ImagePreview = { path: string; url: string } | null;

export function ExecutionResults({ executionId, compact = false }: { executionId: string; compact?: boolean }) {
  const [manifest, setManifest] = useState<ResultManifest | null>(null);
  const [milestones, setMilestones] = useState<string[]>([]);
  const [selectedMilestone, setSelectedMilestone] = useState("");
  const [report, setReport] = useState("");
  const [reportName, setReportName] = useState("");
  const [image, setImage] = useState<ImagePreview>(null);
  const [busy, setBusy] = useState("preview");
  const [error, setError] = useState("");
  const uploadInput = useRef<HTMLInputElement>(null);

  const refresh = async () => {
    setBusy("preview");
    setError("");
    try {
      const [nextManifest, execution] = await Promise.all([fetchResultManifest(executionId), fetchExecution(executionId)]);
      setManifest(nextManifest);
      setMilestones(execution.milestone_order);
      setSelectedMilestone((current) => current && execution.milestone_order.includes(current) ? current : execution.milestone_order[0] ?? "");
    }
    catch (caught) { setError(caught instanceof Error ? caught.message : "No se pudo listar los resultados."); }
    finally { setBusy(""); }
  };

  useEffect(() => {
    let current = true;
    void Promise.all([fetchResultManifest(executionId), fetchExecution(executionId)]).then(([value, execution]) => {
      if (current) {
        setManifest(value);
        setMilestones(execution.milestone_order);
        setSelectedMilestone(execution.milestone_order[0] ?? "");
      }
    }).catch((caught: unknown) => {
      if (current) setError(caught instanceof Error ? caught.message : "No se pudo listar los resultados.");
    }).finally(() => {
      if (current) setBusy("");
    });
    return () => {
      current = false;
    };
  }, [executionId]);

  useEffect(() => () => {
    if (image?.url) URL.revokeObjectURL(image.url);
  }, [image?.url]);

  const viewReport = async (name: string) => {
    setBusy(name); setError("");
    try {
      const blob = await fetchResultReport(executionId, name);
      setReport(await blob.text()); setReportName(name);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "No se pudo abrir el informe."); }
    finally { setBusy(""); }
  };

  const viewImage = async (path: string) => {
    setBusy(path); setError("");
    try {
      const blob = await fetchResultArtifact(executionId, path);
      setImage({ path, url: URL.createObjectURL(blob) });
    } catch (caught) { setError(caught instanceof Error ? caught.message : "No se pudo visualizar la evidencia."); }
    finally { setBusy(""); }
  };

  const download = async () => {
    if (!manifest || busy) return;
    setBusy("export"); setError("");
    try {
      const blob = await exportExecutionResults(executionId, manifest);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `agent-studio-${executionId}.zip`;
      document.body.append(anchor); anchor.click(); anchor.remove();
      URL.revokeObjectURL(url);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "La exportación cambió; vuelve a revisar el contenido."); }
    finally { setBusy(""); }
  };

  const upload = async (file: File | undefined) => {
    if (!file || !selectedMilestone || busy) return;
    setBusy("upload"); setError("");
    try {
      await uploadExecutionEvidence(executionId, selectedMilestone, file);
      await refresh();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "La evidencia no pudo registrarse."); }
    finally { setBusy(""); if (uploadInput.current) uploadInput.current.value = ""; }
  };

  const reports = manifest?.files.filter((item) => ["FINAL_REPORT.md", "SUMMARY.md", "git.json", "usage.csv"].includes(item.path)) ?? [];
  const evidence = manifest?.evidence_items ?? [];
  return <>
    <Card className={compact ? "detail-panel results-panel results-panel-compact" : "detail-panel results-panel"}>
      <div className="card-heading-row"><div><p className="eyebrow">INFORMES Y EVIDENCIAS</p><h2>Resultados</h2></div><div className="results-actions"><Button size="small" onClick={() => void refresh()} disabled={Boolean(busy)} aria-label="Actualizar lista de resultados"><RefreshCw size={14} /> Actualizar</Button></div></div>
      {error && <Notice tone="error" title="Resultados no disponibles">{error}</Notice>}
      {!manifest && busy === "preview" ? <Loading label="Preparando índice de resultados" /> : manifest && <>
        <div className="results-overview"><Badge tone={manifest.complete ? "success" : "warning"}>{manifest.complete ? "Resultados completos" : `Parciales · ${manifest.state}`}</Badge><span>{manifest.file_count} archivos · {formatBytes(manifest.total_size)}</span><small>Revisión {manifest.revision} · {formatDate(manifest.generated_at)}</small></div>
        <p className="subtle-copy">El ZIP se generará a partir de esta revisión. Se volverá a comprobar que el estado no haya cambiado.</p>
        {!manifest.complete && <Notice tone="warning" title="Trabajo pendiente visible">El informe conservará pausas, bloqueos y hitos incompletos; la exportación no los presenta como finalizados.</Notice>}
        <details className="result-summary-preview"><summary>Revisar contenido del ZIP ({manifest.file_count} archivos)</summary><ul className="result-archive-list">{manifest.files.map((item) => <li key={item.path}><code>{item.path}</code><span>{item.kind} · {formatBytes(item.size)} · SHA256 {item.sha256.slice(0, 12)}</span></li>)}</ul><p>El índice permite revisar los nombres y huellas antes de generar la descarga. Las capturas siguen siendo contenido potencialmente sensible y deben inspeccionarse visualmente.</p></details>
        <div className="result-report-list">{reports.map((item) => <div key={item.path} className="result-report-row"><FileText size={15} /><span>{item.path}</span><small>{formatBytes(item.size)}</small><Button size="small" onClick={() => void viewReport(item.path)} disabled={Boolean(busy)}>{busy === item.path ? "Abriendo…" : "Ver"}</Button></div>)}</div>
        <div className="result-evidence-list"><div className="card-heading-row"><strong>Evidencias por hito</strong><div className="results-upload"><select aria-label="Hito de la evidencia" value={selectedMilestone} onChange={(event) => setSelectedMilestone(event.target.value)}>{milestones.map((milestone) => <option key={milestone} value={milestone}>{milestone}</option>)}</select><input ref={uploadInput} className="visually-hidden" type="file" accept="image/png,image/jpeg,image/webp,application/json,text/plain,text/csv,.md" onChange={(event) => void upload(event.currentTarget.files?.[0])} /><Button size="small" onClick={() => uploadInput.current?.click()} disabled={!selectedMilestone || Boolean(busy)}>{busy === "upload" ? "Añadiendo…" : "Añadir evidencia local"}</Button></div></div><small>La evidencia adjunta no cambia el gate de validación. Revisa su procedencia, estado capturado y relación con el árbol antes de usarla como referencia.</small>{evidence.map((item) => { const artifactPath = item.path.startsWith("evidence/") ? item.path : `evidence/${item.path}`; const isImage = [".png", ".jpg", ".jpeg", ".webp"].some((ext) => item.path.toLowerCase().endsWith(ext)); const sourceLabel = item.source === "simulated" ? "Simulada" : item.source === "synthetic" ? "Sintética" : item.source === "user_submitted" ? "Adjuntada" : item.source; return <div key={item.path} className="result-report-row">{isImage ? <ImageIcon size={15} /> : <FileText size={15} />}<span>{item.milestone_id} · {item.type} · {item.display_name ?? item.path.split("/").at(-1)}<small>{item.role} · {sourceLabel} · {evidenceFreshnessLabel(item.freshness)}{item.execution_state ? ` · capturada en ${item.execution_state}` : ""}{item.tree_matches_current ? " · árbol actual vinculado" : " · no valida el árbol actual"}</small></span><small>{formatBytes(item.size)}</small>{isImage && <Button size="small" onClick={() => void viewImage(artifactPath)} disabled={Boolean(busy)}><Eye size={14} /> Ver</Button>}</div>; })}</div>
        <details className="result-summary-preview"><summary>Revisar resumen incluido</summary><pre>{manifest.summary_preview}</pre></details>
        <div className="result-export-row"><span>Se omiten código fuente completo, logs crudos y contenido ajeno.</span><Button variant="primary" onClick={() => void download()} disabled={!manifest || Boolean(busy)}>{busy === "export" ? "Generando ZIP…" : <><Download size={15} /> Descargar resultados</>}</Button></div>
      </>}
    </Card>
    <Modal open={Boolean(reportName)} title={reportName} description="Contenido de texto plano generado desde el estado persistido." onClose={() => { setReportName(""); setReport(""); }} wide>
      <pre className="result-text-preview">{report}</pre>
    </Modal>
    <Modal open={Boolean(image)} title={image?.path ?? "Evidencia visual"} description="Artefacto local incluido en esta revisión de resultados." onClose={() => { if (image) URL.revokeObjectURL(image.url); setImage(null); }} wide>
      {image && <img className="result-image-preview" src={image.url} alt={`Evidencia ${image.path}`} />}
    </Modal>
  </>;
}

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function evidenceFreshnessLabel(value: string) {
  switch (value) {
    case "current": return "Actual";
    case "historical": return "Histórica";
    case "stale": return "Obsoleta";
    case "unbound": return "Sin árbol asociado";
    case "historical_context_unknown": return "Contexto histórico desconocido";
    default: return "Vigencia desconocida";
  }
}
