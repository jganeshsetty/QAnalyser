import {
  AlertCircle,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Radio,
  X,
} from "lucide-react";
import { LEARNING_TOPICS, LEARNING_TOPICS_BY_ID } from "../lib/learningCatalog";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";

export interface LearnConceptPanelProps {
  topicId: string;
  liveTopicId: string;
  followLive: boolean;
  onToggleFollowLive: () => void;
  onSelectTopic: (topicId: string) => void;
  onClose?: () => void;
  inSheet?: boolean;
}

export function LearnConceptPanel({
  topicId,
  liveTopicId,
  followLive,
  onToggleFollowLive,
  onSelectTopic,
  onClose,
  inSheet = false,
}: LearnConceptPanelProps) {
  const effectiveId = followLive ? liveTopicId : topicId;
  const topic =
    LEARNING_TOPICS_BY_ID[effectiveId] ?? LEARNING_TOPICS[0]!;
  const idx = LEARNING_TOPICS.findIndex((t) => t.id === topic.id);

  const goPrev = () => {
    const prev = LEARNING_TOPICS[(idx - 1 + LEARNING_TOPICS.length) % LEARNING_TOPICS.length]!;
    onSelectTopic(prev.id);
  };
  const goNext = () => {
    const next = LEARNING_TOPICS[(idx + 1) % LEARNING_TOPICS.length]!;
    onSelectTopic(next.id);
  };

  const body = (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Badge variant={followLive ? "accent" : "neutral"} className="text-[11px]">
          {followLive && <Radio className="h-3 w-3 animate-pulse" aria-hidden="true" />}
          {followLive ? "Synced to active step" : "Manual browse"}
        </Badge>
        <button
          type="button"
          onClick={onToggleFollowLive}
          className="text-[11px] font-medium text-ink hover:underline"
        >
          {followLive ? "Browse freely" : "Follow live step"}
        </button>
      </div>

      <div className="space-y-1.5">
        <p className="font-mono text-[10px] uppercase tracking-[0.07em] text-ink-muted">
          {topic.category} · {idx + 1} / {LEARNING_TOPICS.length}
        </p>
        <h3 className="text-md font-medium tracking-[-0.015em] text-ink">
          {topic.title}
        </h3>
        <p className="text-xs leading-relaxed text-ink-muted">
          {topic.whyItMatters}
        </p>
      </div>

      <div className="space-y-1">
        <p className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-muted">
          {topic.formulaTitle}
        </p>
        <pre className="overflow-x-auto rounded-none border border-border bg-canvas px-3 py-2.5 font-mono text-[11px] leading-relaxed text-ink">
          {topic.formula}
        </pre>
      </div>

      {/* Synthetic illustrative table — never user data */}
      <div className="overflow-hidden rounded-none border border-border">
        <div className="grid grid-cols-2 border-b border-border bg-surface-muted/55 px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.04em] text-ink-muted">
          <span>{topic.exampleColumns[0]}</span>
          <span>{topic.exampleColumns[1]}</span>
        </div>
        <div className="divide-y divide-border/60 font-mono text-[11px]">
          {topic.examples.map((ex, i) => (
            <div key={i} className="grid grid-cols-2 gap-2 px-3 py-2">
              <span className="text-ink-muted break-words">{ex.before}</span>
              <span className="text-ink font-medium break-words">
                {ex.after}
              </span>
            </div>
          ))}
        </div>
        <p className="border-t border-[var(--divider-soft)] bg-surface-muted/35 px-3 py-1 text-[10px] text-ink-muted">
          Illustrative synthetic example — never your raw rows.
        </p>
      </div>

      <div className="flex items-start gap-2 rounded-none border border-dashed border-border-strong bg-surface-muted px-3 py-2.5 text-[11px] leading-snug text-ink">
        <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <p>{topic.pitfall}</p>
      </div>

      <div className="space-y-1.5">
        <p className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-muted">
          Study references
        </p>
        <ul className="space-y-1.5">
          {topic.references.map((ref) => (
            <li key={ref.url}>
              <a
                href={ref.url}
                target="_blank"
                rel="noopener noreferrer"
                className="flex min-h-9 items-center justify-between gap-2 rounded-none border border-border bg-surface-solid px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-ink hover:text-ink"
              >
                <span className="truncate">{ref.label}</span>
                <ExternalLink className="h-3.5 w-3.5 shrink-0 text-ink-muted" aria-hidden="true" />
              </a>
            </li>
          ))}
        </ul>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-[var(--divider-soft)] pt-3">
        <button
          type="button"
          onClick={goPrev}
          className="inline-flex min-h-10 sm:min-h-8 items-center gap-1 rounded-none border border-border bg-surface-solid px-3 text-xs font-medium text-ink hover:border-border-strong"
        >
          <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Prev
        </button>
        <button
          type="button"
          onClick={goNext}
          className="inline-flex min-h-10 sm:min-h-8 items-center gap-1 rounded-none border border-border bg-surface-solid px-3 text-xs font-medium text-ink hover:border-border-strong"
        >
          Next
          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>
    </div>
  );

  if (inSheet) return body;

  return (
    <Card className={cn("no-print overflow-hidden lg:sticky lg:top-20")}>
      <div className="flex items-center justify-between gap-2 border-b border-border bg-surface-muted/45 px-4 py-3">
        <div className="flex items-center gap-2 min-w-0">
          <BookOpen className="h-4 w-4 shrink-0 text-ink" aria-hidden="true" />
          <span className="text-sm font-medium text-ink truncate">
            How this step works
          </span>
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Collapse study guide"
            className="inline-flex h-8 w-8 items-center justify-center rounded-none border border-border bg-surface-solid text-ink-muted hover:border-border-strong hover:text-ink"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        )}
      </div>
      <div className="p-4">{body}</div>
    </Card>
  );
}
