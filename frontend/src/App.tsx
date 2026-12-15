import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import {
  fetchBackendHealth,
  fetchCodexModel,
  fetchCodexQuotas,
  fetchCodexStatus,
  type BackendHealth,
  type CodexModel,
  type CodexQuotas,
  type CodexStatus,
  type LoadState,
} from "./api";
import "./App.css";

type Diagnostics = {
  backend: LoadState<BackendHealth>;
  codex: LoadState<CodexStatus>;
  model: LoadState<CodexModel>;
  quotas: LoadState<CodexQuotas>;
};

const initialDiagnostics: Diagnostics = {
  backend: { state: "loading" },
  codex: { state: "loading" },
  model: { state: "loading" },
  quotas: { state: "loading" },
};

function App() {
  const [diagnostics, setDiagnostics] = useState(initialDiagnostics);
  const [refreshing, setRefreshing] = useState(false);

  const loadDiagnostics = useCallback(async (): Promise<Diagnostics> => {
    const [backend, codex, model, quotas] = await Promise.all([
      load(fetchBackendHealth),
      load(fetchCodexStatus),
      load(fetchCodexModel),
      load(fetchCodexQuotas),
    ]);
    return { backend, codex, model, quotas };
  }, []);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    setDiagnostics({
      backend: { state: "loading" },
      codex: { state: "loading" },
      model: { state: "loading" },
      quotas: { state: "loading" },
    });
    setDiagnostics(await loadDiagnostics());
    setRefreshing(false);
  }, [loadDiagnostics]);

  useEffect(() => {
    let active = true;
    void loadDiagnostics().then((result) => {
      if (active) setDiagnostics(result);
    });
    return () => { active = false; };
  }, [loadDiagnostics]);

  const isConnected = diagnostics.codex.state === "ready" && diagnostics.codex.value.connected;

  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand" href="#top" aria-label="Agent Studio, inicio">
          <span className="brand-mark" aria-hidden="true"><span /><span /><span /></span>
          <span>agent<span className="brand-light">studio</span></span>
        </a>
        <div className="topbar-right">
          <span className="local-badge"><span className="local-dot" /> LOCAL</span>
          <button className="refresh-button" onClick={() => void refresh()} disabled={refreshing}>
            <span className={refreshing ? "refresh-icon spinning" : "refresh-icon"} aria-hidden="true">↻</span>
            {refreshing ? "Actualizando" : "Actualizar"}
          </button>
        </div>
      </header>

      <section className="intro" id="top">
        <div>
          <p className="eyebrow">ESTADO DEL SISTEMA</p>
          <h1>Diagnóstico local</h1>
          <p className="intro-copy">Conexión, autenticación, modelo y cuota de Codex en este equipo.</p>
        </div>
        <div className={`connection-pill ${isConnected ? "is-online" : "is-offline"}`}>
          <span className="status-dot" />
          {isConnected ? "Codex conectado" : diagnostics.codex.state === "loading" ? "Comprobando Codex" : "Codex desconectado"}
        </div>
      </section>

      <section className="system-grid" aria-label="Estado de servicios">
        <StatusCard
          title="Backend"
          icon="⌘"
          state={diagnostics.backend}
          render={(value) => <><strong>{value.status === "ok" ? "En funcionamiento" : "No disponible"}</strong><span>API local · 127.0.0.1:8000</span></>}
        />
        <StatusCard
          title="Codex App Server"
          icon="◉"
          state={diagnostics.codex}
          render={(value) => <><strong>{value.connected ? "Conectado" : "Desconectado"}</strong><span>{value.cli_version ? `Codex CLI ${value.cli_version}` : `Protocolo ${value.protocol_version}`}</span></>}
        />
        <StatusCard
          title="Autenticación"
          icon="◇"
          state={diagnostics.codex}
          render={(value) => {
            const auth = value.authentication;
            if (auth.state !== "authenticated") {
              const label = auth.state === "unauthenticated" ? "Sin autenticar" : "No disponible";
              return <><strong>{label}</strong><span>Se reutiliza la sesión local de Codex</span></>;
            }
            return <><strong>{auth.provider === "chatgpt" ? "ChatGPT conectado" : "Cuenta conectada"}</strong><span>{auth.plan ? `Plan ${auth.plan}` : "Autenticación activa"}</span></>;
          }}
        />
      </section>

      <section className="detail-grid" aria-label="Modelo y cuotas">
        <article className="panel model-panel">
          <PanelHeading label="MODELO" title="Disponibilidad" icon="✳" />
          <LoadContent state={diagnostics.model}>
            {(model) => model.available ? (
              <>
                <div className="model-row">
                  <div className="model-avatar" aria-hidden="true">L</div>
                  <div className="model-title">
                    <strong>{model.display_name ?? "GPT-6 Luna"}</strong>
                    <span className="model-slug">{model.model}</span>
                  </div>
                  <span className="available-tag"><span className="status-dot" /> Disponible</span>
                </div>
                <div className="model-meta">
                  <div><span>Esfuerzos disponibles</span><strong>{model.supported_reasoning_efforts.join(" · ") || "No informado"}</strong></div>
                  <div><span>En catálogo</span><strong>{model.is_catalog_default ? "Modelo predeterminado" : "No es el predeterminado"}</strong></div>
                  <div><span>Multiagente</span><strong>{model.multi_agent_version ? model.multi_agent_version.toUpperCase() : "No informado"}</strong></div>
                  <div><span>Tier solicitado por la app</span><strong>Estándar</strong></div>
                </div>
              </>
            ) : <EmptyState title="GPT-6 Luna no disponible" message="El modelo no aparece habilitado en el catálogo local de Codex." />}
          </LoadContent>
        </article>

        <article className="panel quota-panel">
          <PanelHeading label="USO DE CUENTA" title="Cuotas incluidas" icon="◷" />
          <LoadContent state={diagnostics.quotas}>
            {(quotas) => quotas.available ? (
              <>
                <div className="quota-allowance">
                  <span className={`allowance-icon ${quotas.ordinary_usage_allowed === true ? "allowance-ok" : "allowance-warn"}`}>
                    {quotas.ordinary_usage_allowed === true ? "✓" : "!"}
                  </span>
                  <span>{quotas.ordinary_usage_allowed === true ? "Uso ordinario permitido" : "Permiso de uso no confirmado"}</span>
                  <span className="sample-time">Actualizado {formatClock(quotas.sampled_at)}</span>
                </div>
                <QuotaWindow title="Ventana de cinco horas" window={quotas.windows.five_hours} />
                <QuotaWindow title="Ventana semanal" window={quotas.windows.weekly} />
                <p className="quota-note">Porcentajes de uso observados en la cuenta; pueden incluir actividad de otras sesiones.</p>
              </>
            ) : <EmptyState title="Cuotas no disponibles" message={quotaReason(quotas.reason)} />}
          </LoadContent>
        </article>
      </section>

      <footer className="footer-note">
        <span className="footer-sparkle">✦</span>
        Las lecturas de cuenta, catálogo y cuota no inician turnos de inferencia.
        <span className="footer-version">AS.01 · Diagnóstico</span>
      </footer>
    </main>
  );
}

type StatusCardProps<T> = {
  title: string;
  icon: string;
  state: LoadState<T>;
  render: (value: T) => ReactNode;
};

function StatusCard<T>({ title, icon, state, render }: StatusCardProps<T>) {
  return (
    <article className="status-card">
      <div className="status-card-top"><span className="status-icon">{icon}</span><span>{title}</span></div>
      <LoadContent state={state}>{(value) => <div className="ready-copy">{render(value)}</div>}</LoadContent>
    </article>
  );
}

function PanelHeading({ label, title, icon }: { label: string; title: string; icon: string }) {
  return (
    <div className="panel-heading">
      <div><p className="eyebrow">{label}</p><h2>{title}</h2></div>
      <span className="panel-icon" aria-hidden="true">{icon}</span>
    </div>
  );
}

function LoadContent<T>({ state, children }: { state: LoadState<T>; children: (value: T) => ReactNode }) {
  if (state.state === "loading") return <div className="loading-lines" role="status" aria-label="Cargando"><span /><span /></div>;
  if (state.state === "error") return <EmptyState title="No se pudo consultar" message={state.message} />;
  return <>{children(state.value)}</>;
}

function QuotaWindow({ title, window }: { title: string; window: CodexQuotas["windows"]["five_hours"] }) {
  if (!window) return null;
  return (
    <div className="quota-window">
      <div className="quota-label-row">
        <strong>{title}</strong>
        <span className="quota-remaining">{window.remaining_percent}% <span>disponible</span></span>
      </div>
      <div className="quota-track" role="progressbar" aria-label={`${title}: ${window.used_percent}% usado`} aria-valuenow={window.used_percent} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${window.used_percent}%` }} />
      </div>
      <div className="quota-detail-row">
        <span>{window.used_percent}% usado</span>
        <span>{window.resets_at ? `Reinicia ${formatReset(window.resets_at)}` : "Reinicio no informado"}</span>
      </div>
    </div>
  );
}

function EmptyState({ title, message }: { title: string; message: string }) {
  return <div className="empty-state"><strong>{title}</strong><span>{message}</span></div>;
}

async function load<T>(request: () => Promise<T>): Promise<LoadState<T>> {
  try {
    return { state: "ready", value: await request() };
  } catch (error) {
    return { state: "error", message: error instanceof Error ? error.message : "Error inesperado" };
  }
}

function formatClock(value: string) {
  return new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit" }).format(new Date(value));
}

function formatReset(value: string) {
  return new Intl.DateTimeFormat("es-ES", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(value));
}

function quotaReason(reason: string | null) {
  if (reason === "codex_disconnected") return "Conecta el Codex App Server y vuelve a actualizar.";
  if (reason === "codex_bucket_unavailable") return "No se recibió el bucket de cuota de Codex.";
  return "Falta una de las dos ventanas requeridas o Codex no confirmó su lectura.";
}

export default App;
