import { BookOpen, Sparkles } from "lucide-react";
import type { ComplianceAuditReport } from "@qanalysis/contracts";
import {
  buildPlainEnglishBullets,
  type UncompressedSavingsInfo,
} from "../lib/roadmapBuilder";
import { AnimatedCircularProgressBar } from "./ui/animated-circular-progress-bar";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";

export interface PlainEnglishReportProps {
  audit: ComplianceAuditReport;
  uncompressed: UncompressedSavingsInfo | null;
  onStudyTopic: (topicId: string) => void;
}

export function PlainEnglishReport({
  audit,
  uncompressed,
  onStudyTopic,
}: PlainEnglishReportProps) {
  const bullets = buildPlainEnglishBullets(audit, uncompressed);
  const delta = audit.metrics.qualityDelta;

  return (
    <Card className="overflow-hidden print-avoid-break">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-border bg-surface-muted/35 px-5 py-4 sm:px-6">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-ink" aria-hidden="true" />
            <h3 className="text-md font-medium text-ink">
              What happened to your data (in plain words)
            </h3>
          </div>
          <p className="text-xs text-ink-muted">
            Deterministic summary compiled from executed rules — click any line to study the technique.
          </p>
        </div>

        <div className="flex items-center gap-3">
          <AnimatedCircularProgressBar
            value={audit.metrics.qualityScoreAfter}
            size={68}
            strokeWidth={6}
            label={audit.metrics.qualityScoreAfter.toFixed(1)}
            sublabel="score"
          />
          <div className="text-xs tabular-nums">
            <p className="font-medium text-ink">
              {delta >= 0 ? "+" : ""}
              {delta.toFixed(1)} pts
            </p>
            <p className="text-ink-muted">
              from {audit.metrics.qualityScoreBefore.toFixed(1)}
            </p>
          </div>
        </div>
      </div>

      <ul className="divide-y divide-border/65">
        {bullets.map((b) => (
          <li
            key={b.id}
            className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 sm:px-6"
          >
            <div className="min-w-0 flex-1 space-y-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-muted">
                  {b.category}
                </span>
                {b.metricBadge && (
                  <Badge variant={b.tone} className="px-2 py-0 text-[10px] tabular-nums">
                    {b.metricBadge}
                  </Badge>
                )}
              </div>
              <p className="text-xs sm:text-sm leading-snug text-ink">{b.text}</p>
            </div>
            <button
              type="button"
              onClick={() => onStudyTopic(b.learnTopicId)}
              className="no-print inline-flex min-h-9 sm:min-h-7 shrink-0 items-center gap-1 rounded-none border border-border bg-surface-solid px-2.5 text-[11px] font-medium text-ink-muted transition-colors hover:border-ink hover:text-ink"
            >
              <BookOpen className="h-3 w-3" aria-hidden="true" />
              Learn why
            </button>
          </li>
        ))}
      </ul>
    </Card>
  );
}
