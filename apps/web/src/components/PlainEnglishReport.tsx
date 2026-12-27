import type { ComplianceAuditReport } from "@qanalysis/contracts";
import {
  buildPlainEnglishBullets,
  type UncompressedSavingsInfo,
} from "../lib/roadmapBuilder";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";

export interface PlainEnglishReportProps {
  audit: ComplianceAuditReport;
  uncompressed: UncompressedSavingsInfo | null;
}

export function PlainEnglishReport({
  audit,
  uncompressed,
}: PlainEnglishReportProps) {
  const bullets = buildPlainEnglishBullets(audit, uncompressed);

  return (
    <Card className="overflow-hidden print-avoid-break">
      <div className="border-b border-border px-6 py-5 sm:px-8">
        <h3 className="text-lg font-normal tracking-[-0.02em] text-ink">
          What happened to your data
        </h3>
        <p className="mt-1 text-sm text-ink-muted">
          A simple summary of the real changes made to your file.
        </p>
      </div>

      <ul className="divide-y divide-[var(--divider-soft)]">
        {bullets.map((b) => (
          <li
            key={b.id}
            className="flex flex-wrap items-center justify-between gap-4 px-6 py-4 sm:px-8"
          >
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
                  {b.category}
                </span>
                {b.metricBadge && (
                  <Badge variant={b.tone} className="px-2 py-0 text-[10px] tabular-nums">
                    {b.metricBadge}
                  </Badge>
                )}
              </div>
              <p className="text-sm leading-relaxed text-ink">{b.text}</p>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
