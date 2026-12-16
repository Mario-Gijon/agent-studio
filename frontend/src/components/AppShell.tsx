import type { ReactNode } from "react";
import {
  Activity,
  CircleHelp,
  Clock3,
  FolderKanban,
  Home,
  Plus,
  Settings2,
  ShieldCheck,
  Workflow,
} from "lucide-react";
import type { AppData } from "../AppState";
import { Button, Badge } from "./ui";

const navigation = [
  { key: "inicio", label: "Inicio", icon: Home, path: "#/inicio" },
  { key: "proyectos", label: "Proyectos", icon: FolderKanban, path: "#/proyectos" },
  { key: "historial", label: "Historial", icon: Clock3, path: "#/historial" },
  { key: "ajustes", label: "Ajustes", icon: Settings2, path: "#/ajustes" },
];

function sectionFor(path: string) {
  if (path.startsWith("#/proyectos")) return "proyectos";
  if (path.startsWith("#/historial")) return "historial";
  if (path.startsWith("#/ajustes")) return "ajustes";
  return "inicio";
}

function titleFor(path: string) {
  if (path.startsWith("#/nueva")) return "Nueva ejecución";
  if (path.startsWith("#/ejecucion/")) return "Detalle de ejecución";
  return navigation.find((item) => item.key === sectionFor(path))?.label ?? "Inicio";
}

export function AppShell({
  state,
  path,
  children,
  toast,
  onDismissToast,
}: {
  state: AppData;
  path: string;
  children: ReactNode;
  toast: { message: string; tone: "success" | "error" | "info" } | null;
  onDismissToast: () => void;
}) {
  const activeSection = sectionFor(path);
  const backendOnline = state.health?.status === "ok";
  return (
    <div className="app-frame">
      <aside className="sidebar">
        <a className="brand" href="#/inicio" aria-label="Agent Studio, Inicio">
          <span className="brand-symbol"><Workflow size={19} strokeWidth={2.2} /></span>
          <span className="brand-copy">Agent<span>Studio</span></span>
        </a>

        <div className="nav-caption">ESPACIO DE TRABAJO</div>
        <nav className="primary-nav" aria-label="Navegación principal">
          {navigation.map(({ key, label, icon: Icon, path: destination }) => (
            <a
              key={key}
              href={destination}
              className={`nav-link ${activeSection === key ? "nav-link-active" : ""}`}
              aria-current={activeSection === key ? "page" : undefined}
            >
              <Icon size={17} strokeWidth={1.8} aria-hidden="true" />
              <span>{label}</span>
              {key === "historial" && state.executions.length > 0 && (
                <span className="nav-count">{state.executions.length}</span>
              )}
            </a>
          ))}
        </nav>

        <div className="sidebar-bottom">
          {state.testEnvironment && (
            <div className="sidebar-test-badge">
              <Activity size={14} />
              <span>Simulación aislada</span>
            </div>
          )}
          <div className="autonomy-lock">
            <ShieldCheck size={16} aria-hidden="true" />
            <div><strong>Inferencia live</strong><span>Deshabilitada</span></div>
          </div>
          <a className="help-link" href="https://github.com/Mario-Gijon/agent-studio" target="_blank" rel="noreferrer">
            <CircleHelp size={15} aria-hidden="true" />
            <span>Ayuda del proyecto</span>
          </a>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="breadcrumbs"><span>Agent Studio</span><span className="crumb-separator">/</span><strong>{titleFor(path)}</strong></div>
          <div className="topbar-actions">
            <div className={`connection-indicator ${backendOnline ? "connected" : "disconnected"}`}>
              <span className="connection-dot" />
              <span>{backendOnline ? "Backend local" : "Sin conexión"}</span>
            </div>
            {state.testEnvironment && <Badge tone="warning">Datos de prueba</Badge>}
            <Button
              variant="primary"
              size="small"
              onClick={() => state.navigate("#/nueva")}
              aria-label="Nueva ejecución"
            >
              <Plus size={16} />
              <span>Nueva ejecución</span>
            </Button>
          </div>
        </header>

        {state.testEnvironment && (
          <div className="test-banner" role="status">
            <ShieldCheck size={15} />
            <strong>Entorno de pruebas aislado</strong>
            <span>App Server simulado · cuotas sintéticas · ningún turno real</span>
          </div>
        )}

        <main className="page-content min-w-0" id="main-content">{children}</main>
        <footer className="app-footer">
          <span><span className="footer-status-dot" /> Aplicación local</span>
          <span>GPT-6 Luna · tier estándar · solo configuración autorizada</span>
        </footer>
      </div>

      <nav className="mobile-nav" aria-label="Navegación móvil">
        {navigation.map(({ key, label, icon: Icon, path: destination }) => (
          <a key={key} href={destination} className={activeSection === key ? "mobile-nav-active" : ""} aria-current={activeSection === key ? "page" : undefined}>
            <Icon size={18} aria-hidden="true" /><span>{label}</span>
          </a>
        ))}
      </nav>

      {toast && (
        <div className={`toast toast-${toast.tone}`} role={toast.tone === "error" ? "alert" : "status"}>
          <span>{toast.message}</span>
          <button type="button" onClick={onDismissToast} aria-label="Cerrar aviso">×</button>
        </div>
      )}
    </div>
  );
}
