export const statusLabels: Record<string, string> = {
  PENDING_AUTHORIZATION: "Pendiente de autorización",
  READY: "Preparada",
  RUNNING: "En curso",
  STOPPING: "Deteniéndose",
  PAUSED: "Pausada",
  INTERRUPTION_UNCONFIRMED: "Parada sin confirmar",
  RECOVERY_REQUIRED: "Reconciliación necesaria",
  PUBLICATION_PENDING: "Publicación pendiente",
  BLOCKED: "Bloqueada",
  FAILED: "Fallida",
  COMPLETED: "Completada",
  CANCELLED: "Cancelada",
};

export const milestoneStatusLabels: Record<string, string> = {
  PENDING: "Pendiente",
  ORCHESTRATING: "Coordinando",
  IMPLEMENTING: "Implementando",
  VALIDATING: "Validando",
  CORRECTING: "Corrigiendo",
  CHECKPOINTING: "Guardando checkpoint",
  COMPLETED: "Completado",
  BLOCKED: "Bloqueado",
  FAILED: "Fallido",
  PAUSED: "Pausado",
};

export const roleLabels: Record<string, string> = {
  orchestrator: "Orchestrator",
  implementer: "Implementer",
  validator: "Validator",
};

export function statusTone(status: string): "neutral" | "success" | "warning" | "danger" | "violet" {
  if (["COMPLETED", "VERIFIED"].includes(status)) return "success";
  if (["RUNNING"].includes(status)) return "violet";
  if (["PAUSED", "STOPPING", "PUBLICATION_PENDING", "READY", "PENDING_AUTHORIZATION"].includes(status)) return "warning";
  if (["FAILED", "BLOCKED", "RECOVERY_REQUIRED", "INTERRUPTION_UNCONFIRMED", "RECONCILIATION_REQUIRED"].includes(status)) return "danger";
  return "neutral";
}

export function formatDate(value: string | null | undefined, options: Intl.DateTimeFormatOptions = {}) {
  if (!value) return "No informado";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "No informado";
  return new Intl.DateTimeFormat("es-ES", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    ...options,
  }).format(date);
}

export function relativeReset(value: string | null | undefined, now = Date.now()) {
  if (!value) return "reinicio no informado";
  const target = new Date(value).valueOf();
  if (Number.isNaN(target)) return "reinicio no informado";
  const minutes = Math.max(0, Math.round((target - now) / 60_000));
  if (minutes < 60) return `reinicia en ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours < 24) return `reinicia en ${hours} h ${rest} min`;
  const days = Math.floor(hours / 24);
  return `reinicia en ${days} d ${hours % 24} h`;
}

export function quotaAge(sampledAt: string | null, maximumAge: number | undefined, now = Date.now()) {
  if (!sampledAt || !maximumAge) return { text: "antigüedad no disponible", valid: false };
  const age = Math.max(0, Math.floor((now - new Date(sampledAt).valueOf()) / 1000));
  const text = age < 60 ? `hace ${age} s` : `hace ${Math.floor(age / 60)} min`;
  return { text, valid: age <= maximumAge };
}

export function shortSha(value: string | null | undefined) {
  return value ? value.slice(0, 8) : "—";
}

export function formatPercent(value: number | null | undefined) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "Sin datos";
  return `${Math.max(0, Math.min(100, value)).toFixed(value % 1 ? 1 : 0)}%`;
}

export function parsePathList(value: string) {
  return [...new Set(value.split(/[\n,]/).map((item) => item.trim()).filter(Boolean))];
}

export function humanizeError(error: unknown) {
  if (error instanceof Error && error.message) return error.message;
  return "No se pudo completar la operación. Revisa el estado y vuelve a intentarlo.";
}
