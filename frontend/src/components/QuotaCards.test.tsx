import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { QuotaCards } from "./QuotaCards";
import type { CodexQuotas } from "../api/types";

describe("QuotaCards", () => {
  it("does not invent zero quota when the supervisor has no sample", () => {
    render(<QuotaCards quotas={null} />);

    expect(screen.getAllByText("Sin datos válidos")).toHaveLength(2);
    expect(screen.queryByText("0%")).not.toBeInTheDocument();
  });

  it("marks an old observation and never presents it as current", () => {
    const quotas: CodexQuotas = {
      available: false,
      bucket: "codex",
      ordinary_usage_allowed: true,
      windows: {
        five_hours: { used_percent: 67, remaining_percent: 33, window_duration_minutes: 300, resets_at: null },
        weekly: null,
      },
      sampled_at: "2020-01-01T00:00:00Z",
      freshness: {
        state: "stale",
        age_seconds: 100,
        maximum_age_seconds: 30,
        event_continuity_valid: true,
        window_age_seconds: { five_hours: 100, weekly: null },
        ordinary_usage_age_seconds: 100,
        resets_valid: false,
      },
      reason: "stale_quota_snapshot",
    };
    render(<QuotaCards quotas={quotas} />);

    expect(screen.getByText("33%")).toBeInTheDocument();
    expect(screen.getAllByText("Dato anterior")).toHaveLength(1);
    expect(screen.getByText(/No válida para autorizar/)).toBeInTheDocument();
  });
});
