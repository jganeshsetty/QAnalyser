import * as React from "react";
import { estimateJobTier } from "./landingData";
import { RollButton } from "../ui/roll-button";
import { cn } from "../../lib/utils";

export interface CostEstimatorSectionProps {
  onOpenWorkspace: () => void;
}

const SLIDER_STOPS_MB = [10, 100, 500, 1024, 5120, 20480, 51200, 102400, 153600];

function formatSliderSize(mb: number): string {
  if (mb < 1024) return `${mb} MB`;
  return `${Math.round(mb / 1024)} GB`;
}

export function CostEstimatorSection({
  onOpenWorkspace,
}: CostEstimatorSectionProps) {
  const [stopIdx, setStopIdx] = React.useState(2); // default 500 MB
  const sizeMb = SLIDER_STOPS_MB[stopIdx] ?? 500;
  const estimate = estimateJobTier(sizeMb);

  const tiers = [
    {
      id: "small" as const,
      number: "01",
      tag: "Under 1 GB",
      title: "Standard files",
      subtitle: "Everyday spreadsheets, CSVs, and small folders.",
      bullets: [
        "Best for CSV, Excel (.xlsx), and ZIP archives",
        "> 90% verified cleaning accuracy with safety checks",
        "Download cleaned CSV, Parquet, ZIP, and summary report",
      ],
      cta: "Upload Small File",
    },
    {
      id: "large" as const,
      number: "02",
      tag: "1 GB – 100 GB",
      title: "Large cloud batch",
      subtitle: "Configured for AWS Batch Spot (awaiting quota).",
      bullets: [
        "Batch queue, image, & chunked S3 upload configured",
        "AWS is currently not accepting the Spot quota increase request",
        "For immediate > 1 GB jobs, use our local workstation guide on GitHub",
      ],
      cta: "Open Workspace",
    },
    {
      id: "custom" as const,
      number: "03",
      tag: "Over 100 GB",
      title: "Local workstation mode",
      subtitle: "Massive archives cleaned directly on your machine.",
      bullets: [
        "Clone QAnalyser from GitHub & run DuckDB out-of-core locally",
        "No upload bottlenecks, 100% private disk spilling on your SSD",
        "Step-by-step > 100 GB setup guide inside our README",
      ],
      cta: "View >100 GB Guide",
    },
  ];

  return (
    <section id="sizes" className="scroll-mt-20 border-b border-border">
      <div className="mx-auto max-w-[1440px] px-4 py-12 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
        <div className="mb-8 sm:mb-10 max-w-xl space-y-3">
          <p className="qa-eyebrow">File size guide</p>
          <h2 className="text-[clamp(1.6rem,4.5vw,3.1rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
            From small spreadsheets to 100 GB folders
          </h2>
          <p className="text-sm sm:text-base text-ink-muted">
            QAnalysis is a cloud SaaS best for CSV and Excel (.xlsx) files — pack datasets or folders into a ZIP archive under 1 GB for instant cloud processing, or run the local DuckDB engine from GitHub for 100 GB+ files.
          </p>
        </div>

        {/* Interactive Size Slider */}
        <div className="glass-surface mb-6 p-4 sm:p-6 space-y-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <label
              htmlFor="dataset-size-slider"
              className="font-mono text-xs uppercase tracking-[0.1em] text-ink-muted"
            >
              Your file size:{" "}
              <span className="font-semibold text-ink">
                {formatSliderSize(sizeMb)}
              </span>
            </label>
            <span className="text-sm text-ink">
              {estimate.workerLabel} · <span className="text-ink-muted">{estimate.speedLabel}</span>
            </span>
          </div>

          <input
            id="dataset-size-slider"
            type="range"
            min={0}
            max={SLIDER_STOPS_MB.length - 1}
            step={1}
            value={stopIdx}
            onChange={(e) => setStopIdx(Number(e.target.value))}
            className="qa-slider"
            aria-valuetext={formatSliderSize(sizeMb)}
          />

          <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted">
            <span>10 MB</span>
            <span>1 GB</span>
            <span>100 GB</span>
            <span>150 GB+</span>
          </div>
        </div>

        {/* 3 Glassy Tier Cards with crisp hover lift */}
        <div className="grid gap-4 lg:grid-cols-3">
          {tiers.map((tier) => {
            const highlighted = estimate.tier === tier.id;
            return (
              <div
                key={tier.id}
                className={cn(
                  "glass-surface glass-card-hover flex flex-col justify-between p-6 sm:p-7",
                  highlighted && "border-ink bg-surface-solid ring-1 ring-inset ring-ink",
                )}
              >
                <div className="space-y-4">
                  <div className="flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em]">
                    <span className="text-ink font-medium">{tier.number}</span>
                    <span
                      className={cn(
                        "border px-2 py-0.5",
                        highlighted
                          ? "border-ink bg-ink text-canvas"
                          : "border-border text-ink-muted",
                      )}
                    >
                      {tier.tag}
                    </span>
                  </div>

                  <div className="space-y-1">
                    <h3 className="text-xl font-normal tracking-[-0.025em] text-ink">
                      {tier.title}
                    </h3>
                    <p className="text-sm text-ink-muted">{tier.subtitle}</p>
                  </div>

                  <ul className="space-y-2.5 border-t border-border pt-4 text-sm text-ink-muted">
                    {tier.bullets.map((b) => (
                      <li key={b} className="flex items-start gap-2.5">
                        <span aria-hidden="true" className="font-mono text-xs text-ink shrink-0">
                          +
                        </span>
                        <span>{b}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="mt-7">
                  <RollButton
                    variant={highlighted ? "primary" : "secondary"}
                    size="default"
                    className="w-full"
                    onClick={() => {
                      if (tier.id === "custom") {
                        window.open(
                          "https://github.com/jganeshsetty/QAnalyser",
                          "_blank",
                          "noopener,noreferrer",
                        );
                      } else {
                        onOpenWorkspace();
                      }
                    }}
                  >
                    {tier.cta}
                  </RollButton>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
