import { AlertCircle, Clock3, Gauge, RotateCw } from "lucide-react";
import type { CodexQuotas, QuotaWindow } from "../api/types";
import { formatDate, formatPercent, quotaAge, relativeReset } from "../lib/format";
import { Badge, Card, EmptyState } from "./ui";

export function QuotaCards({
  quotas,
  synthetic = false,
  compact = false,
}: {
  quotas: CodexQuotas | null;
  synthetic?: boolean;
  compact?: boolean;
}) {
  const freshness = quotaAge(
    quotas?.sampled_at ?? null,
    quotas?.freshness?.maximum_age_seconds,
  );
  const current = Boolean(quotas?.available && freshness.valid && quotas.freshness?.state === "fresh");
  return (
    <div className={`quota-card-grid ${compact ? "quota-card-grid-compact" : ""}`}>
      <QuotaCard
        title="Ventana de cinco horas"
        window={quotas?.windows.five_hours ?? null}
        sampledAt={quotas?.sampled_at ?? null}
        current={current}
        hasData={Boolean(quotas?.windows.five_hours)}
        synthetic={synthetic}
        compact={compact}
        freshnessText={freshness.text}
        reason={quotas?.reason ?? null}
      />
      <QuotaCard
        title="Ventana semanal"
        window={quotas?.windows.weekly ?? null}
        sampledAt={quotas?.sampled_at ?? null}
        current={current}
        hasData={Boolean(quotas?.windows.weekly)}
        synthetic={synthetic}
        compact={compact}
        freshnessText={freshness.text}
        reason={quotas?.reason ?? null}
      />
    </div>
  );
}

function QuotaCard({
  title,
  window,
  sampledAt,
  current,
  hasData,
  synthetic,
  compact,
  freshnessText,
  reason,
}: {
  title: string;
  window: QuotaWindow | null;
  sampledAt: string | null;
  current: boolean;
  hasData: boolean;
  synthetic: boolean;
  compact: boolean;
  freshnessText: string;
  reason: string | null;
}) {
  return (
    <Card className={`quota-card ${compact ? "quota-card-compact" : ""}`}>
      <div className="quota-card-heading">
        <div className="quota-title"><Gauge size={16} /><strong>{title}</strong></div>
        {synthetic && <Badge tone="warning">Sintética</Badge>}
        {!synthetic && hasData && !current && <Badge tone="warning">Dato anterior</Badge>}
      </div>
      {!window ? (
        <EmptyState
          icon={<AlertCircle size={18} />}
          title="Sin datos válidos"
          message={reason === "codex_disconnected" ? "Conecta Codex para leer esta ventana." : "El backend todavía no dispone de esta ventana de cuota."}
        />
      ) : (
        <>
          <div className="quota-main-value">
            <strong>{formatPercent(window.remaining_percent)}</strong>
            <span>disponible</span>
          </div>
          <div
            className="quota-meter"
            role="progressbar"
            aria-label={`${title}, ${formatPercent(window.remaining_percent)} disponible`}
            aria-valuenow={Math.max(0, Math.min(100, window.remaining_percent))}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <span style={{ width: `${Math.max(0, Math.min(100, window.remaining_percent))}%` }} />
          </div>
          <div className="quota-card-details">
            <span>{formatPercent(window.used_percent)} usado{!current && " en la última lectura"}</span>
            <span><RotateCw size={12} /> {relativeReset(window.resets_at)}</span>
          </div>
          <div className={`quota-sample ${current ? "" : "sample-stale"}`}>
            <Clock3 size={12} />
            <span>{current ? "Lectura vigente" : `No válida para autorizar · ${freshnessText}`}</span>
            <span className="quota-sample-date">{formatDate(sampledAt, { year: undefined, day: undefined })}</span>
          </div>
        </>
      )}
    </Card>
  );
}
