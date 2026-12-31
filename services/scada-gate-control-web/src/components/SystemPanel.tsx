import Link from "next/link";
import { AlertTriangle, ChevronRight } from "lucide-react";
import type { SiteSummary } from "@/lib/api";
import { hasUnpairedSurrogate } from "@/lib/gates";
import {
  STATUS_COLOR_VAR,
  type ConnectionSummary as Summary,
} from "@/lib/status";
import { ConnectionSummary } from "./ConnectionSummary";

export type SystemPanelProps = {
  summary: Summary;
  error?: string | null;
  sites?: readonly SiteSummary[];
  selectedId?: string | null;
  onSelectSite?: (id: string) => void;
};

/** Floating operational overlay: system title, connection health, and gate list. */
export function SystemPanel({
  summary,
  error,
  sites,
  selectedId,
  onSelectSite,
}: SystemPanelProps) {
  return (
    <section
      className="w-[340px] rounded-2xl border border-border bg-surface/80 p-4 shadow-lg backdrop-blur"
      aria-label="แผงสถานะระบบ (System status panel)"
    >
      <h1 className="text-base font-bold leading-tight text-fg">
        ระบบควบคุมประตูระบายน้ำ มูลบน เฟส 2
      </h1>
      <p className="mb-3 text-xs text-fg-muted">
        RID Munbon Phase 2 — Gate Control
      </p>
      {error ? (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-offline/60 bg-offline/10 p-2 text-xs text-fg"
          style={{ borderColor: "var(--color-offline)" }}
        >
          <AlertTriangle
            aria-hidden
            className="mt-0.5 size-4 shrink-0"
            style={{ color: "var(--color-offline)" }}
          />
          <span>
            เชื่อมต่อ API ไม่ได้ (Cannot reach the gate API). {error}.
            กำลังลองใหม่อัตโนมัติ (retrying automatically).
          </span>
        </div>
      ) : (
        <ConnectionSummary summary={summary} />
      )}
      {sites && sites.length > 0 ? (
        <ul
          aria-label="รายการประตูน้ำ (Gates list)"
          className="mt-3 max-h-60 space-y-1.5 overflow-y-auto border-t border-border/60 pt-3"
        >
          {sites.map((site) => {
            const isSelected = site.id === selectedId;
            const color = STATUS_COLOR_VAR[site.markerColor];
            return (
              <li
                key={site.id}
                className={`flex items-center gap-2 rounded-lg border px-2 py-1.5 text-xs ${
                  isSelected
                    ? "border-primary bg-surface-high"
                    : "border-border/60 bg-surface-low/60"
                }`}
              >
                <button
                  type="button"
                  onClick={() => onSelectSite?.(site.id)}
                  aria-pressed={isSelected}
                  className="flex min-w-0 flex-1 items-center gap-2 text-left text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <span
                    aria-hidden
                    className="size-2 shrink-0 rounded-full"
                    style={{ background: color }}
                  />
                  <span className="truncate font-medium">{site.name}</span>
                </button>
                {!hasUnpairedSurrogate(site.id) ? (
                  <Link
                    href={`/gates/${encodeURIComponent(site.id)}`}
                    className="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-border px-2 py-1 text-[11px] font-semibold text-fg hover:bg-surface-high focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    aria-label={`ควบคุม ${site.name} (Control ${site.name})`}
                  >
                    ควบคุม
                    <ChevronRight aria-hidden className="size-3" />
                  </Link>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
