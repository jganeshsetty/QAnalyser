import * as React from "react";
import type { JobMode } from "@qanalysis/contracts";
import {
  AlertCircle,
  FileSpreadsheet,
  FolderOpen,
  Trash2,
  Upload,
} from "lucide-react";
import {
  buildManifestSelection,
  extractDroppedEntries,
  extractEntriesFromFileList,
  type SelectedLocalFile,
  type SkippedLocalFile,
} from "../lib/uploader";
import { formatBytes, formatCount } from "../lib/format";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { RollButton } from "./ui/roll-button";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";
import { Switch } from "./ui/switch";
import { BlurFade } from "./ui/blur-fade";

export interface UploadDropzoneProps {
  datasetName: string;
  onDatasetNameChange: (name: string) => void;
  mode: JobMode;
  onModeChange: (mode: JobMode) => void;
  selectedFiles: SelectedLocalFile[];
  skippedFiles: SkippedLocalFile[];
  onAddSelection: (
    files: SelectedLocalFile[],
    skipped: SkippedLocalFile[],
    inferredName?: string,
  ) => void;
  onRemoveFile: (id: string) => void;
  onClearFiles: () => void;
  onSubmit: () => void;
  submitting: boolean;
  submitError: string | null;
  storageMode: "s3" | "local_dev" | null;
}

const FORMAT_LABELS: Record<string, string> = {
  csv: "CSV",
  tsv: "TSV",
  xlsx: "Excel",
  parquet: "Parquet",
  jsonl: "JSONL",
  json: "JSON",
  zip: "ZIP",
  gz: "GZIP",
};

function inferDatasetName(files: SelectedLocalFile[]): string | undefined {
  const first = files[0];
  if (!first) return undefined;
  const segments = first.relativePath.split("/");
  if (segments.length > 1 && segments[0]) {
    return segments[0].slice(0, 160);
  }
  return first.fileName.replace(/\.[^.]+$/, "").slice(0, 160) || "Dataset";
}

export function UploadDropzone({
  datasetName,
  onDatasetNameChange,
  mode,
  onModeChange,
  selectedFiles,
  skippedFiles,
  onAddSelection,
  onRemoveFile,
  onClearFiles,
  onSubmit,
  submitting,
  submitError,
  storageMode,
}: UploadDropzoneProps) {
  const [dragging, setDragging] = React.useState(false);
  const [scanningFolder, setScanningFolder] = React.useState(false);
  const dragDepthRef = React.useRef(0);
  const fileInputRef = React.useRef<HTMLInputElement>(null);
  const folderInputRef = React.useRef<HTMLInputElement>(null);

  const existingPaths = React.useMemo(
    () => new Set(selectedFiles.map((f) => f.relativePath)),
    [selectedFiles],
  );

  const totalBytes = React.useMemo(
    () => selectedFiles.reduce((acc, f) => acc + f.sizeBytes, 0),
    [selectedFiles],
  );

  const handleEntries = React.useCallback(
    (entries: Array<{ file: File; rawPath: string }>) => {
      const result = buildManifestSelection(entries, existingPaths);
      const inferred =
        !datasetName.trim() && selectedFiles.length === 0
          ? inferDatasetName(result.files)
          : undefined;
      onAddSelection(result.files, result.skipped, inferred);
    },
    [existingPaths, datasetName, selectedFiles.length, onAddSelection],
  );

  const onFileInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files?.length) return;
    handleEntries(extractEntriesFromFileList(e.target.files));
    e.target.value = "";
  };

  const onDragEnter = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragDepthRef.current += 1;
    setDragging(true);
  };

  const onDragOver = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = "copy";
  };

  const onDragLeave = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setDragging(false);
  };

  const onDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragDepthRef.current = 0;
    setDragging(false);
    setScanningFolder(true);
    try {
      const entries = await extractDroppedEntries(e.dataTransfer);
      handleEntries(entries);
    } finally {
      setScanningFolder(false);
    }
  };

  const canSubmit =
    selectedFiles.length > 0 && datasetName.trim().length > 0 && !submitting;

  const autoApply = mode === "auto_apply";

  return (
    <BlurFade>
      <div className="space-y-6">
        <div className="max-w-2xl space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="accent">Cloud Data Cleaning SaaS</Badge>
            <Badge variant="neutral">Best for CSV &amp; Excel (.xlsx)</Badge>
            <Badge variant="neutral">&gt; 90% Verified Accuracy</Badge>
          </div>
          <h1 className="text-2xl sm:text-3xl font-medium tracking-[-0.025em] text-ink">
            Profile and clean datasets in the cloud
          </h1>
          <p className="text-base text-ink-muted leading-relaxed">
            QAnalysis is a zero-setup data cleaning SaaS. Upload your <strong className="font-medium text-ink">CSV file</strong> directly or compress your dataset or multi-file folder into a{" "}
            <strong className="font-medium text-ink">ZIP archive (.zip)</strong> under 1 GB for 3×–5× faster upload and automatic per-table cleaning. Raw rows never reach an LLM.
          </p>
        </div>

        <Card className="overflow-hidden">
          <div
            onDragEnter={onDragEnter}
            onDragOver={onDragOver}
            onDragLeave={onDragLeave}
            onDrop={onDrop}
            className={cn(
              "relative flex flex-col items-center justify-center px-6 py-10 sm:py-12 text-center transition-[background-color,border-color] duration-150",
              dragging
                ? "bg-surface-muted border-b border-ink"
                : "border-b border-border",
            )}
          >
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".csv,.zip,.xlsx,.tsv,.parquet,.jsonl,.ndjson,.json,.gz"
              onChange={onFileInputChange}
              className="hidden"
              aria-hidden="true"
            />
            <input
              ref={folderInputRef}
              type="file"
              multiple
              {...({
                webkitdirectory: "",
                directory: "",
              } as React.InputHTMLAttributes<HTMLInputElement>)}
              onChange={onFileInputChange}
              className="hidden"
              aria-hidden="true"
            />

            <div
              className={cn(
                "mb-4 flex h-12 w-12 items-center justify-center rounded-none border transition-colors",
                dragging
                  ? "border-ink bg-surface-muted text-ink"
                  : "border-border bg-surface-solid text-ink-muted",
              )}
            >
              <Upload className="h-5 w-5" aria-hidden="true" />
            </div>

            <p className="text-md font-medium text-ink">
              {scanningFolder
                ? "Scanning dropped folders…"
                : dragging
                  ? "Release to stage files for upload"
                  : "Upload a ZIP archive (.zip) or CSV / Excel files"}
            </p>
            <p className="mt-1.5 text-sm text-ink">
              Priority: <span className="font-mono text-xs bg-surface-muted px-1.5 py-0.5">.csv</span>{" "}
              <span className="font-mono text-xs bg-surface-muted px-1.5 py-0.5">.zip</span>{" "}
              <span className="text-ink-muted">· Also supports Excel (.xlsx), TSV, Parquet, JSON, JSONL, .gz</span>
            </p>
            <p className="mt-1 text-xs text-ink-muted/90">
              Recommended: Pack your dataset or multiple CSV/Excel spreadsheets into a standard <span className="font-mono">.zip</span> file under 1 GB.
            </p>

            <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
              <Button
                variant="secondary"
                onClick={() => fileInputRef.current?.click()}
                disabled={submitting || scanningFolder}
              >
                <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
                Select Files
              </Button>
              <Button
                variant="secondary"
                onClick={() => folderInputRef.current?.click()}
                disabled={submitting || scanningFolder}
              >
                <FolderOpen className="h-4 w-4" aria-hidden="true" />
                Select Folder
              </Button>
            </div>

            <p className="mt-4 text-xs text-ink-muted">
              Flat-memory streaming: lazy chunk slicing (8 MB+ adaptive parts),
              bounded concurrency (2 files × 3 parts), no full-file buffering in RAM.
            </p>
          </div>

          {selectedFiles.length > 0 && (
            <div className="border-b border-border">
              <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-3 sm:px-6 bg-surface-muted/45">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
                  <span className="font-medium text-ink tabular-nums">
                    {formatCount(selectedFiles.length)}{" "}
                    {selectedFiles.length === 1 ? "file" : "files"} staged
                  </span>
                  <span className="text-ink-muted">·</span>
                  <span className="text-ink-muted tabular-nums">
                    {formatBytes(totalBytes)} total
                  </span>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={onClearFiles}
                  disabled={submitting}
                >
                  Clear all
                </Button>
              </div>

              <div className="max-h-72 overflow-x-auto overflow-y-auto">
                <table className="w-full min-w-[560px] text-left text-sm">
                  <thead className="sticky top-0 bg-surface-solid text-xs font-medium text-ink-muted border-b border-border">
                    <tr>
                      <th className="px-5 py-2.5 sm:px-6">Relative path</th>
                      <th className="px-3 py-2.5">Format</th>
                      <th className="px-3 py-2.5 text-right">Size</th>
                      <th className="px-3 py-2.5 text-right">Multipart plan</th>
                      <th className="w-14 px-3 py-2.5 text-right">
                        <span className="sr-only">Remove</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/70">
                    {selectedFiles.map((file) => (
                      <tr
                        key={file.id}
                        className="transition-colors hover:bg-surface-muted/40"
                      >
                        <td className="px-5 py-2.5 sm:px-6">
                                <span className="block max-w-[200px] sm:max-w-[360px] truncate font-mono text-xs text-ink">
                            {file.relativePath}
                          </span>
                        </td>
                        <td className="px-3 py-2.5">
                          <Badge variant="neutral">
                            {FORMAT_LABELS[file.fileFormat] ?? file.fileFormat}
                          </Badge>
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-ink">
                          {formatBytes(file.sizeBytes)}
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-xs text-ink-muted">
                          {file.totalParts}{" "}
                          {file.totalParts === 1 ? "part" : "parts"} ·{" "}
                          {formatBytes(file.partSizeBytes, 0)}
                        </td>
                        <td className="px-3 py-2.5 text-right">
                          <Button
                            variant="ghost"
                            size="icon"
                            onClick={() => onRemoveFile(file.id)}
                            disabled={submitting}
                            aria-label={`Remove ${file.relativePath}`}
                            className="h-9 w-9 sm:h-8 sm:w-8"
                          >
                            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {skippedFiles.length > 0 && (
            <div className="border-b border-border bg-surface-muted px-5 py-3 sm:px-6">
              <div className="flex items-start gap-2 text-xs text-ink">
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <div className="space-y-1">
                  <p className="font-medium">
                    Skipped {formatCount(skippedFiles.length)}{" "}
                    {skippedFiles.length === 1 ? "item" : "items"}
                  </p>
                  <p className="text-ink/90">
                    {skippedFiles
                      .slice(0, 4)
                      .map((s) => `${s.rawPath} (${s.reason.replace(/_/g, " ")})`)
                      .join(" · ")}
                    {skippedFiles.length > 4
                      ? ` · +${skippedFiles.length - 4} more`
                      : ""}
                  </p>
                </div>
              </div>
            </div>
          )}

          <div className="grid gap-5 p-5 sm:grid-cols-[1fr_auto] sm:items-end sm:p-6">
            <div className="space-y-4">
              <div className="max-w-md space-y-1.5">
                <label
                  htmlFor="dataset-name-input"
                  className="block text-sm font-medium text-ink"
                >
                  Dataset name
                </label>
                <input
                  id="dataset-name-input"
                  type="text"
                  maxLength={160}
                  value={datasetName}
                  onChange={(e) => onDatasetNameChange(e.target.value)}
                  placeholder="e.g. q4-orders-warehouse-export"
                  disabled={submitting}
                  className="min-h-11 sm:min-h-10 w-full rounded-none border border-border-strong bg-surface-solid px-3.5 text-sm text-ink placeholder:text-ink-muted/70 transition-colors focus:border-accent focus:outline-none"
                />
              </div>

              <div className="flex items-start justify-between gap-4 sm:max-w-lg rounded-none bg-surface-muted/55 px-3.5 py-3">
                <div className="space-y-0.5">
                  <label
                    htmlFor="cleaning-mode-switch"
                    className="block text-sm font-medium text-ink cursor-pointer"
                  >
                    {autoApply
                      ? "Auto-apply safe recipe"
                      : "Review rules before cleaning"}
                  </label>
                  <p className="text-xs text-ink-muted leading-relaxed">
                    {autoApply
                      ? "Runs Pass 1–4 uninterrupted after upload using validated whitelisted operations."
                      : "Pauses after Pass 2 so you can inspect anomalies, edit rules, and pick PII masking strategies."}
                  </p>
                </div>
                <Switch
                  id="cleaning-mode-switch"
                  checked={autoApply}
                  onCheckedChange={(checked) =>
                    onModeChange(checked ? "auto_apply" : "review_rules")
                  }
                  disabled={submitting}
                  aria-label="Toggle auto-apply safe recipe mode"
                />
              </div>
            </div>

            <div className="flex flex-col items-stretch sm:items-end gap-2">
              <RollButton
                variant="primary"
                size="lg"
                onClick={onSubmit}
                disabled={!canSubmit}
                className="w-full sm:w-auto"
              >
                {submitting ? "Initializing job…" : "Upload & Profile"}
              </RollButton>
              <p className="text-xs text-ink-muted text-center sm:text-right">
                {storageMode === "s3"
                  ? "Encrypted cloud upload · CSV/ZIP priority · Best under 1 GB"
                  : storageMode === "local_dev"
                    ? "Local development mode · CSV/ZIP priority · Best under 1 GB"
                    : "Temporary 12h private workspace · CSV/ZIP priority · Best under 1 GB"}
              </p>
            </div>
          </div>

          <div className="border-t border-border bg-surface-muted/40 px-5 py-4 sm:px-6 space-y-2.5">
            <p className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink">
              Upload Guide &amp; Precautions
            </p>
            <div className="grid gap-3 text-xs text-ink-muted sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-0.5">
                <p className="font-medium text-ink">ZIP large or multi-file folders</p>
                <p>Prioritize single <span className="font-mono">.csv</span> or <span className="font-mono">.zip</span> uploads under 1 GB for fastest processing.</p>
              </div>
              <div className="space-y-0.5">
                <p className="font-medium text-ink">Check sensitive &amp; ML toggles</p>
                <p>Use Review mode to verify auto-detected PII hashing on text columns or optional ML scaling.</p>
              </div>
              <div className="space-y-0.5">
                <p className="font-medium text-ink">No passwords or hidden scripts</p>
                <p>Remove passwords from <span className="font-mono">.xlsx</span>/<span className="font-mono">.zip</span> files and keep a backup copy until verified.</p>
              </div>
              <div className="space-y-0.5">
                <p className="font-medium text-ink">&gt; 90% accuracy · 12h auto-delete</p>
                <p>Verified by DuckDB quality checks and metadata-only AI with 0 raw rows exposed.</p>
              </div>
            </div>
          </div>

          {submitError && (
            <div
              role="alert"
              className="border-t border-ink bg-ink px-5 py-3 text-sm text-canvas sm:px-6"
            >
              {submitError}
            </div>
          )}
        </Card>
      </div>
    </BlurFade>
  );
}
