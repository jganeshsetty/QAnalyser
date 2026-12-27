import type { SupportedFileFormat } from "@qanalysis/contracts";

export const PREVIEW_HEAD_BYTES = 262_144; // 256 KB strict slice cap — never buffers full files.
const MAX_PREVIEW_COLUMNS = 120;
const BATCH_THRESHOLD_BYTES = 1024 * 1024 * 1024; // 1 GiB

export type RoughColumnKind = "number" | "date" | "boolean" | "text" | "mixed" | "empty";

export interface PreviewColumnHint {
  name: string;
  roughKind: RoughColumnKind;
  emptyInSample: number;
  disguisedInSample: number;
}

export interface BrowserFilePreview {
  fileName: string;
  fileFormat: SupportedFileFormat;
  sizeBytes: number;
  inspectedBytes: number;
  isTextSampled: boolean;
  delimiter: string | null;
  hasUtf8Bom: boolean;
  estimatedRows: number | null;
  sampleRowsRead: number;
  columnCount: number | null;
  columns: PreviewColumnHint[];
  disguisedNullHitsInSample: number;
  computeRoute: "local_t4g" | "batch_spot_r7gd";
  effectiveBytesEstimate: number;
  estimatedUploadSeconds: number;
  note: string;
}

const DISGUISED_LOWER = new Set([
  "n/a",
  "na",
  "n.a.",
  "null",
  "none",
  "nan",
  "-",
  "--",
  "?",
  "unknown",
  "tbd",
  "nil",
  "error",
  "#n/a",
  "#value!",
  "#ref!",
  "#div/0!",
  "#name?",
  "missing",
  "undefined",
  "not available",
]);

function effectiveSizeForRouting(sizeBytes: number, format: SupportedFileFormat): number {
  if (format === "gz") return Math.round(sizeBytes * 4.5);
  if (format === "zip") return Math.round(sizeBytes * 3.5);
  return sizeBytes;
}

function detectDelimiter(headerLine: string, format: SupportedFileFormat): string {
  if (format === "tsv") return "\t";
  const candidates = [",", "\t", ";", "|"];
  let best = ",";
  let bestCount = -1;
  for (const delim of candidates) {
    let count = 0;
    let inQuotes = false;
    for (let i = 0; i < headerLine.length; i++) {
      const ch = headerLine[i];
      if (ch === '"') inQuotes = !inQuotes;
      else if (!inQuotes && ch === delim) count++;
    }
    if (count > bestCount) {
      bestCount = count;
      best = delim;
    }
  }
  return best;
}

function splitDelimitedLine(line: string, delimiter: string): string[] {
  const fields: string[] = [];
  let cur = "";
  let inQuotes = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i]!;
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        cur += '"';
        i++;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === delimiter && !inQuotes) {
      fields.push(cur);
      cur = "";
    } else {
      cur += ch;
    }
  }
  fields.push(cur);
  return fields;
}

function inferRoughKind(values: string[]): RoughColumnKind {
  let nums = 0;
  let dates = 0;
  let bools = 0;
  let texts = 0;
  for (const raw of values) {
    const v = raw.trim();
    if (!v || DISGUISED_LOWER.has(v.toLowerCase())) continue;
    const cleanedNum = v.replace(/[$€£₹,%\s]/g, "");
    if (/^\(?-?\d+(?:\.\d+)?\)?$/.test(cleanedNum) && cleanedNum !== "-" && cleanedNum !== "") {
      nums++;
    } else if (
      /^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}/.test(v) ||
      /^\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}$/.test(v)
    ) {
      dates++;
    } else if (/^(true|false|yes|no)$/i.test(v)) {
      bools++;
    } else {
      texts++;
    }
  }
  const total = nums + dates + bools + texts;
  if (total === 0) return "empty";
  if (nums / total >= 0.8) return "number";
  if (dates / total >= 0.8) return "date";
  if (bools / total >= 0.8) return "boolean";
  if (texts / total >= 0.8) return "text";
  return "mixed";
}

/**
 * Inspect only the first 256 KB of a local File in <15ms — safe for 100 GB files.
 * Never retains raw cell values; returns schema hints & aggregate counts only.
 */
export async function inspectLocalFilePreview(
  file: File,
  format: SupportedFileFormat,
): Promise<BrowserFilePreview> {
  const effectiveBytesEstimate = effectiveSizeForRouting(file.size, format);
  const computeRoute: BrowserFilePreview["computeRoute"] =
    effectiveBytesEstimate >= BATCH_THRESHOLD_BYTES ? "batch_spot_r7gd" : "local_t4g";
  // Conservative 5 MB/s browser uplink baseline for ETA hint.
  const estimatedUploadSeconds = Math.max(1, Math.round(file.size / (5 * 1024 * 1024)));

  if (format === "parquet" || format === "zip" || format === "gz" || format === "xlsx") {
    const label =
      format === "zip"
        ? "ZIP archive (server inspects Central Directory via HTTP Range before download)"
        : format === "gz"
          ? "GZIP stream (streams directly into DuckDB; ~4.5× uncompressed estimate)"
          : format === "parquet"
            ? "Columnar Parquet (uploads directly at peak efficiency; schema profiled in cloud)"
            : "Excel workbook (normalized server-side with multi-header detection)";
    return {
      fileName: file.name,
      fileFormat: format,
      sizeBytes: file.size,
      inspectedBytes: 0,
      isTextSampled: false,
      delimiter: null,
      hasUtf8Bom: false,
      estimatedRows: null,
      sampleRowsRead: 0,
      columnCount: null,
      columns: [],
      disguisedNullHitsInSample: 0,
      computeRoute,
      effectiveBytesEstimate,
      estimatedUploadSeconds,
      note: label,
    };
  }

  const headSize = Math.min(file.size, PREVIEW_HEAD_BYTES);
  const rawBuffer = await file.slice(0, headSize).arrayBuffer();
  const bytes = new Uint8Array(rawBuffer);
  const hasUtf8Bom =
    bytes.length >= 3 && bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
  const text = new TextDecoder("utf-8", { fatal: false }).decode(
    hasUtf8Bom ? bytes.subarray(3) : bytes,
  );

  // Drop the last potentially truncated line when we didn't read the whole file.
  const rawLines = text.split(/\r?\n/);
  const lines =
    headSize < file.size && rawLines.length > 1 ? rawLines.slice(0, -1) : rawLines;
  const nonEmptyLines = lines.filter((l) => l.trim().length > 0);

  if (nonEmptyLines.length === 0) {
    return {
      fileName: file.name,
      fileFormat: format,
      sizeBytes: file.size,
      inspectedBytes: headSize,
      isTextSampled: true,
      delimiter: null,
      hasUtf8Bom,
      estimatedRows: 0,
      sampleRowsRead: 0,
      columnCount: 0,
      columns: [],
      disguisedNullHitsInSample: 0,
      computeRoute,
      effectiveBytesEstimate,
      estimatedUploadSeconds,
      note: "No non-empty text lines found in the first 256 KB.",
    };
  }

  if (format === "jsonl" || format === "json") {
    const keys = new Set<string>();
    let parsedRows = 0;
    for (const line of nonEmptyLines.slice(0, 60)) {
      try {
        const obj = JSON.parse(line);
        if (obj && typeof obj === "object" && !Array.isArray(obj)) {
          for (const k of Object.keys(obj)) {
            if (keys.size < MAX_PREVIEW_COLUMNS) keys.add(k);
          }
          parsedRows++;
        }
      } catch {
        // Multi-line JSON array; skip partial lines gracefully.
      }
    }
    const avgLineBytes = Math.max(1, headSize / Math.max(1, nonEmptyLines.length));
    return {
      fileName: file.name,
      fileFormat: format,
      sizeBytes: file.size,
      inspectedBytes: headSize,
      isTextSampled: true,
      delimiter: null,
      hasUtf8Bom,
      estimatedRows: parsedRows > 0 ? Math.max(1, Math.round(file.size / avgLineBytes)) : null,
      sampleRowsRead: parsedRows,
      columnCount: keys.size > 0 ? keys.size : null,
      columns: Array.from(keys).map((name) => ({
        name,
        roughKind: "mixed",
        emptyInSample: 0,
        disguisedInSample: 0,
      })),
      disguisedNullHitsInSample: 0,
      computeRoute,
      effectiveBytesEstimate,
      estimatedUploadSeconds,
      note:
        parsedRows > 0
          ? `Sampled ${parsedRows} JSON object(s) from the first ${Math.round(headSize / 1024)} KB.`
          : "JSON structure detected; full schema will be extracted in Pass 1.",
    };
  }

  // CSV / TSV
  const headerLine = nonEmptyLines[0]!;
  const delimiter = detectDelimiter(headerLine, format);
  const rawHeaders = splitDelimitedLine(headerLine, delimiter)
    .map((h, i) => h.replace(/^\ufeff/, "").trim() || `col_${i + 1}`)
    .slice(0, MAX_PREVIEW_COLUMNS);

  const dataLines = nonEmptyLines.slice(1, 201);
  const sampleBuckets: string[][] = rawHeaders.map(() => []);
  const emptyCounts = rawHeaders.map(() => 0);
  const disguisedCounts = rawHeaders.map(() => 0);
  let totalDisguised = 0;

  for (const line of dataLines) {
    const cells = splitDelimitedLine(line, delimiter);
    for (let c = 0; c < rawHeaders.length; c++) {
      const val = (cells[c] ?? "").trim();
      if (val === "") {
        emptyCounts[c]! += 1;
      } else if (DISGUISED_LOWER.has(val.toLowerCase())) {
        disguisedCounts[c]! += 1;
        totalDisguised += 1;
      } else if (sampleBuckets[c]!.length < 120) {
        sampleBuckets[c]!.push(val);
      }
    }
  }

  const dataBytes = Math.max(1, headSize - headerLine.length - 1);
  const avgRowBytes =
    dataLines.length > 0
      ? Math.max(
          1,
          dataLines.reduce((acc, l) => acc + l.length + 1, 0) / dataLines.length,
        )
      : dataBytes;
  const estRows =
    headSize >= file.size
      ? Math.max(0, nonEmptyLines.length - 1)
      : Math.max(dataLines.length, Math.round((file.size - headerLine.length) / avgRowBytes));

  const delimName =
    delimiter === "\t" ? "Tab (TSV)" : delimiter === ";" ? "Semicolon (;)" : delimiter === "|" ? "Pipe (|)" : "Comma (,)";

  return {
    fileName: file.name,
    fileFormat: format,
    sizeBytes: file.size,
    inspectedBytes: headSize,
    isTextSampled: true,
    delimiter,
    hasUtf8Bom,
    estimatedRows: estRows,
    sampleRowsRead: dataLines.length,
    columnCount: rawHeaders.length,
    columns: rawHeaders.map((name, i) => ({
      name,
      roughKind: inferRoughKind(sampleBuckets[i] ?? []),
      emptyInSample: emptyCounts[i] ?? 0,
      disguisedInSample: disguisedCounts[i] ?? 0,
    })),
    disguisedNullHitsInSample: totalDisguised,
    computeRoute,
    effectiveBytesEstimate,
    estimatedUploadSeconds,
    note: `${delimName}${hasUtf8Bom ? " · UTF-8 BOM stripped automatically" : ""} · ${dataLines.length} row(s) peeked from first ${Math.max(1, Math.round(headSize / 1024))} KB`,
  };
}

/** Suggest a clean SQL-safe snake_case header matching the backend normalizer. */
export function suggestSnakeHeader(raw: string, index: number): string {
  const cleaned = raw
    .replace(/\ufeff/g, "")
    .replace(/\u00a0/g, " ")
    .trim()
    .replace(/\(\$\)/g, "_usd")
    .replace(/%/g, " pct ")
    .replace(/[^A-Za-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .toLowerCase();
  if (!cleaned) return `col_${index + 1}`;
  return (/^\d/.test(cleaned) ? `col_${cleaned}` : cleaned).slice(0, 64);
}
