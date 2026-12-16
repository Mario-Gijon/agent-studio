import { useMemo, useState } from "react";
import type { SyntheticEvent } from "react";
import { CheckCircle2, ExternalLink, FolderCog, Info, ShieldAlert, Sparkles } from "lucide-react";
import { api, fetchAgentInstructions, fetchAgentSkill } from "../api";
import { useAppState } from "../AppState";
import { Badge, Button, Card, Field, Notice, SectionHeader } from "../components/ui";

export function SettingsView() {
  const app = useAppState();
  const [worktreeRootOverride, setWorktreeRootOverride] = useState<string | null>(null);
  const [protectedBranchesOverride, setProtectedBranchesOverride] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const catalog = app.agents;
  const worktreeRoot = worktreeRootOverride ?? app.settings?.worktree_root ?? "";
  const protectedBranches = protectedBranchesOverride ?? app.settings?.protected_branches.join("\n") ?? "";

  const save = async () => {
    setSaving(true); setError(""); setMessage("");
    try {
      await api.patch("/api/v1/settings", {
        worktree_root: worktreeRoot.trim(),
        protected_branches: [...new Set(protectedBranches.split(/[\n,]/).map((item) => item.trim()).filter(Boolean))],
      });
      await app.refresh();
      setWorktreeRootOverride(null);
      setProtectedBranchesOverride(null);
      setMessage("Preferencias locales actualizadas.");
    } catch (caught) { setError(caught instanceof Error ? caught.message : "No se pudieron guardar los ajustes."); }
    finally { setSaving(false); }
  };

  const toggleNotifications = async () => {
    setSaving(true); setError(""); setMessage("");
    try {
      await api.patch("/api/v1/settings", { notifications_enabled: !app.settings?.notifications_enabled });
      await app.refresh();
      setMessage("Preferencia de notificaciones actualizada.");
    } catch (caught) { setError(caught instanceof Error ? caught.message : "No se pudo actualizar la preferencia."); }
    finally { setSaving(false); }
  };

  const profileRows = useMemo(() => Object.entries(catalog?.roles ?? {}), [catalog]);

  return (
    <div className="view-stack">
      <SectionHeader eyebrow="ENTORNO LOCAL" title="Ajustes" description="Consulta el runtime y cambia solo las preferencias locales permitidas." action={<Button onClick={() => void app.refresh()}>Actualizar</Button>} />
      {app.testEnvironment && <Notice tone="warning" title="Entorno de pruebas">Conexión y cuotas son datos simulados dentro de un directorio temporal. No representan la cuenta real.</Notice>}
      {message && <Notice tone="success" title="Guardado">{message}</Notice>}
      {error && <Notice tone="error" title="No se pudo guardar">{error}</Notice>}
      <div className="settings-grid">
        <Card className="settings-card"><div className="settings-card-title"><span><Sparkles size={16} /></span><div><p className="eyebrow">CODEX APP SERVER</p><h2>Conexión y modelo</h2></div></div>
          <div className="settings-status-list"><SettingRow label="Estado" value={app.codex?.connected ? "Conectado" : "No disponible"} tone={app.codex?.connected ? "success" : "warning"} /><SettingRow label="Codex CLI" value={app.codex?.cli_version ?? "Sin lectura"} /><SettingRow label="App Server" value={app.codex?.server_version ?? app.codex?.protocol_version ?? "Sin versión"} /><SettingRow label="Autenticación ChatGPT" value={app.codex?.authentication.state === "authenticated" ? "Autenticado" : app.codex?.authentication.state ?? "No disponible"} tone={app.codex?.authentication.state === "authenticated" ? "success" : "warning"} /><SettingRow label="GPT-6 Luna" value={app.model?.available ? "Disponible" : app.model?.reason ?? "No confirmado"} tone={app.model?.available ? "success" : "warning"} /><SettingRow label="Tier solicitado" value={app.model?.available ? app.model.standard_tier_requested : "Estándar / sin confirmación"} /></div>
          <Notice tone="info" title="Inicio real deshabilitado">La interfaz no envía turnos al App Server. No modifica la configuración global de Codex.</Notice>
        </Card>
        <Card className="settings-card"><div className="settings-card-title"><span><FolderCog size={16} /></span><div><p className="eyebrow">PREFERENCIAS PERMITIDAS</p><h2>Directorios y ramas</h2></div></div>
          <Field label="Raíz de worktrees" hint="El backend valida ruta absoluta, identidad y separación respecto al checkout."><input value={worktreeRoot} onChange={(event) => setWorktreeRootOverride(event.target.value)} /></Field>
          <Field label="Ramas protegidas" hint="Una por línea. main y master permanecen protegidas."><textarea rows={4} value={protectedBranches} onChange={(event) => setProtectedBranchesOverride(event.target.value)} /></Field>
          <Button variant="primary" onClick={() => void save()} disabled={saving || !worktreeRoot.trim()}>{saving ? "Guardando…" : "Guardar ajustes"}</Button>
        </Card>
        <Card className="settings-card settings-paths"><div className="settings-card-title"><span><Info size={16} /></span><div><p className="eyebrow">RUTAS LOCALES</p><h2>Configuración y datos</h2></div></div>
          <PathRow label="Datos Agent Studio" value={app.settings?.data_directory} /><PathRow label="Preferencias Agent Studio" value={app.settings?.config_directory} /><PathRow label="Configuración Codex (solo lectura)" value={app.settings?.codex_config_directory} /><PathRow label="Worktrees" value={app.settings?.worktree_root} />
        </Card>
        <Card className="settings-card"><div className="settings-card-title"><span><Info size={16} /></span><div><p className="eyebrow">NOTIFICACIONES</p><h2>Escritorio Linux</h2></div></div><p>Los avisos se derivan de estados y eventos persistidos. Si notify-send no está disponible, el estado de ejecución no cambia.</p><SettingRow label="Notificaciones locales" value={app.settings?.notifications_enabled ? "Activadas" : "Desactivadas"} tone={app.settings?.notifications_enabled ? "success" : "neutral"} /><Button onClick={() => void toggleNotifications()} disabled={saving}>{app.settings?.notifications_enabled ? "Desactivar" : "Activar"}</Button></Card>
        <Card className="settings-card"><div className="settings-card-title"><span><ShieldAlert size={16} /></span><div><p className="eyebrow">PERFILES DE AGENTES</p><h2>Capacidades verificadas</h2></div></div>
          {profileRows.length ? <div className="agent-profile-list">{profileRows.map(([role, profile]) => <div className="agent-profile" key={role}><div className="agent-profile-heading"><strong>{role}</strong><Badge>{profile.default_sandbox}</Badge><Badge>{profile.approval_policy}</Badge></div><div className="skill-chips">{profile.allowed_skills.map((skill) => <code key={skill}>{skill}</code>)}</div><CatalogResourceDetails label={`Instrucciones · ${role}`} load={() => fetchAgentInstructions(role)} /></div>)}</div> : <p className="subtle-copy">El catálogo del backend no está disponible.</p>}
          <div className="settings-meta"><span>Modelo <b>{catalog?.model ?? "gpt-6-luna"}</b></span><span>Servicio <b>{catalog?.service_tier === "default" ? "Estándar" : catalog?.service_tier ?? "sin catálogo"}</b></span><span>Esfuerzos <b>{catalog?.supported_efforts.join(" · ") ?? "sin catálogo"}</b></span></div>
          <div className="catalog-skills"><strong>Skills disponibles ({catalog?.skills.length ?? 0})</strong><div className="skill-chips">{catalog?.skills.map((skill) => <code key={skill}>{skill}</code>)}</div>{catalog?.skills.map((skill) => <CatalogResourceDetails key={skill} label={skill} load={() => fetchAgentSkill(skill)} />)}</div>
          {catalog?.hooks && <Notice tone="info" title="Hooks">{catalog.hooks.detail}</Notice>}
        </Card>
        <Card className="settings-card settings-limitations"><div className="settings-card-title"><span><CheckCircle2 size={16} /></span><div><p className="eyebrow">CONTROLES Y LÍMITES</p><h2>Condiciones del runtime</h2></div></div>
          <ul>{(catalog?.permission_limitations ?? ["El sandbox no equivale a aislamiento del sistema operativo.", "La configuración multiagente y los procesos externos tienen límites de observabilidad."]).map((item) => <li key={item}>{item}</li>)}<li>Los worktrees separan árboles Git; no son un sandbox.</li><li>Red y raíces adicionales requieren autorización específica.</li><li>Full access requiere autorización explícita y no es aislamiento.</li></ul>
          {app.testEnvironment && <div className="settings-test-info"><Badge tone="warning">Simulador JSON-RPC</Badge><span>Repositorio, remoto bare y cuotas sintéticas temporales</span></div>}
          <a className="settings-doc-link" href="https://github.com/Mario-Gijon/agent-studio/blob/feat/agent-studio-mvp/README.md" target="_blank" rel="noreferrer">Documentación del proyecto <ExternalLink size={13} /></a>
        </Card>
      </div>
    </div>
  );
}

function SettingRow({ label, value, tone = "neutral" }: { label: string; value: string; tone?: "neutral" | "success" | "warning" }) {
  return <div className="settings-row"><span>{label}</span><strong><Badge tone={tone}>{value}</Badge></strong></div>;
}
function PathRow({ label, value }: { label: string; value?: string }) {
  return <div className="path-row"><span>{label}</span><code>{value ?? "No disponible"}</code></div>;
}

function CatalogResourceDetails({ label, load }: { label: string; load: () => Promise<{ content: string; sha256?: string }> }) {
  const [content, setContent] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const onToggle = (event: SyntheticEvent<HTMLDetailsElement>) => {
    if (!event.currentTarget.open || content || loading) return;
    setLoading(true); setError("");
    void load().then((result) => setContent(result.content)).catch(() => setError("El recurso versionado no está disponible.")).finally(() => setLoading(false));
  };
  return <details className="catalog-resource" onToggle={onToggle}><summary>{label}</summary>{loading ? <p>Cargando instrucciones…</p> : error ? <p role="alert">{error}</p> : content ? <pre>{content}</pre> : null}</details>;
}
