import { describe, expect, it } from "vitest";
import { R2_MAX_PARTS, R2_MIN_PART_SIZE } from "@qanalysis/contracts";
import { buildApiUrl, isLocalDevJobUrl, resolveApiBaseUrl } from "../src/lib/api";
import {
  formatBytes,
  formatCount,
  formatDuration,
  formatPercent,
  formatRatio,
  truncateHash,
} from "../src/lib/format";
import { resolveInitialTheme } from "../src/lib/theme";
import {
  buildManifestSelection,
  computeRetryDelayMs,
  getPartByteRange,
  normalizeEtag,
  planFileParts,
} from "../src/lib/uploader";

describe("format utilities", () => {
  it("formats byte sizes cleanly", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(8 * 1024 * 1024)).toBe("8.0 MB");
    expect(formatBytes(30 * 1024 * 1024 * 1024)).toBe("30.0 GB");
    expect(formatBytes(null)).toBe("—");
  });

  it("formats durations cleanly", () => {
    expect(formatDuration(450)).toBe("450 ms");
    expect(formatDuration(3200)).toBe("3.2 s");
    expect(formatDuration(15000)).toBe("15 s");
    expect(formatDuration(125000)).toBe("2m 05s");
    expect(formatDuration(3720000)).toBe("1h 2m");
  });

  it("formats counts, percentages, ratios, and hashes", () => {
    expect(formatCount(1234567)).toBe("1,234,567");
    expect(formatPercent(0.1234)).toBe("12.3%");
    expect(formatRatio(3.456)).toBe("3.46×");
    expect(truncateHash("a".repeat(64), 8, 6)).toBe("aaaaaaaa…aaaaaa");
    expect(truncateHash("short")).toBe("short");
    expect(truncateHash(null)).toBe("—");
  });
});

describe("theme resolution", () => {
  it("prefers explicit stored choice over system setting", () => {
    expect(resolveInitialTheme("light", true)).toBe("light");
    expect(resolveInitialTheme("dark", false)).toBe("dark");
    expect(resolveInitialTheme(null, true)).toBe("dark");
    expect(resolveInitialTheme(null, false)).toBe("light");
  });
});

describe("multipart chunk planning & invariants", () => {
  it("slices a 30 GB file without gaps, overlaps, or exceeding R2 max parts", () => {
    const thirtyGb = 30 * 1024 * 1024 * 1024;
    const plan = planFileParts(thirtyGb);

    expect(plan.partSizeBytes).toBeGreaterThanOrEqual(R2_MIN_PART_SIZE);
    expect(plan.totalParts).toBeLessThanOrEqual(R2_MAX_PARTS);

    let covered = 0;
    let prevEnd = 0;
    for (let partNumber = 1; partNumber <= plan.totalParts; partNumber++) {
      const range = getPartByteRange(thirtyGb, plan.partSizeBytes, partNumber);
      expect(range.start).toBe(prevEnd);
      expect(range.end).toBeGreaterThan(range.start);
      expect(range.sizeBytes).toBe(range.end - range.start);
      if (partNumber < plan.totalParts) {
        expect(range.sizeBytes).toBe(plan.partSizeBytes);
      }
      covered += range.sizeBytes;
      prevEnd = range.end;
    }

    expect(prevEnd).toBe(thirtyGb);
    expect(covered).toBe(thirtyGb);
  });

  it("handles zero-byte files cleanly", () => {
    const plan = planFileParts(0);
    expect(plan.totalParts).toBe(1);
    expect(getPartByteRange(0, plan.partSizeBytes, 1)).toEqual({
      partNumber: 1,
      start: 0,
      end: 0,
      sizeBytes: 0,
    });
  });

  it("scales part size up for multi-terabyte inputs to stay under R2 limit", () => {
    const twoTb = 2 * 1024 * 1024 * 1024 * 1024;
    const plan = planFileParts(twoTb);
    expect(plan.totalParts).toBeLessThanOrEqual(R2_MAX_PARTS);
    expect(plan.partSizeBytes * plan.totalParts).toBeGreaterThanOrEqual(twoTb);
  });

  it("computes bounded exponential retry backoff with jitter", () => {
    expect(computeRetryDelayMs(0, 400, 8000, () => 0)).toBe(300);
    expect(computeRetryDelayMs(0, 400, 8000, () => 1)).toBe(500);
    expect(computeRetryDelayMs(1, 400, 8000, () => 0.5)).toBe(800);
    expect(computeRetryDelayMs(10, 400, 8000, () => 0.5)).toBe(8000);
  });

  it("normalizes quoted and unquoted ETags", () => {
    expect(normalizeEtag('"abc123def"')).toBe("abc123def");
    expect(normalizeEtag("  xyz789  ")).toBe("xyz789");
    expect(normalizeEtag('""')).toBeNull();
    expect(normalizeEtag(null)).toBeNull();
  });
});

describe("manifest path sanitization & filtering", () => {
  function makeFile(name: string, size: number): File {
    return new File([new Uint8Array(Math.min(size, 4))], name, {
      type: "text/csv",
    });
  }

  it("preserves nested relative paths and skips hidden, unsupported, duplicate, and traversal entries", () => {
    const selection = buildManifestSelection([
      { file: makeFile("part-000.csv", 4), rawPath: "warehouse/2026/part-000.csv" },
      { file: makeFile("events.jsonl", 4), rawPath: "warehouse\\2026\\events.jsonl" },
      { file: makeFile(".DS_Store", 4), rawPath: "warehouse/.DS_Store" },
      { file: makeFile("notes.txt", 4), rawPath: "warehouse/notes.txt" },
      { file: makeFile("secret.csv", 4), rawPath: "../secret.csv" },
      { file: makeFile("part-000.csv", 4), rawPath: "warehouse/2026/part-000.csv" },
      { file: makeFile("mac.csv", 4), rawPath: "__MACOSX/warehouse/mac.csv" },
    ]);

    expect(selection.files.map((f) => f.relativePath)).toEqual([
      "warehouse/2026/part-000.csv",
      "warehouse/2026/events.jsonl",
    ]);
    expect(selection.files.map((f) => f.fileFormat)).toEqual(["csv", "jsonl"]);
    expect(selection.skipped.map((s) => s.reason)).toEqual([
      "hidden_system_file",
      "unsupported_format",
      "invalid_path",
      "duplicate_path",
      "hidden_system_file",
    ]);
  });
});

describe("Vercel API base URL & cross-origin auth guard", () => {
  it("resolves VITE_API_BASE_URL cleanly and falls back to relative /api paths when unset", () => {
    expect(resolveApiBaseUrl("")).toBe("");
    expect(resolveApiBaseUrl("   ")).toBe("");
    expect(resolveApiBaseUrl("https://qanalysis-edge.example.workers.dev///")).toBe(
      "https://qanalysis-edge.example.workers.dev",
    );

    expect(buildApiUrl("/api/health", "")).toBe("/api/health");
    expect(buildApiUrl("api/jobs", "https://qanalysis-edge.example.workers.dev/")).toBe(
      "https://qanalysis-edge.example.workers.dev/api/jobs",
    );
  });

  it("allows local_dev bearer header only on page origin or configured API origin, never presigned R2 URLs", () => {
    expect(
      isLocalDevJobUrl(
        "http://127.0.0.1:8787/api/jobs/job-1/uploads/local/file-1/1",
        "job-1",
        "uploads",
        "http://127.0.0.1:8787",
      ),
    ).toBe(true);

    expect(
      isLocalDevJobUrl(
        "https://evil.example.com/api/jobs/job-1/uploads/local/file-1/1",
        "job-1",
        "uploads",
        "https://qanalysis-edge.example.workers.dev",
      ),
    ).toBe(false);

    expect(
      isLocalDevJobUrl(
        "https://acct.r2.cloudflarestorage.com/bucket/clean/job-1/part-000.parquet?X-Amz-Signature=abc",
        "job-1",
        "downloads",
        "https://qanalysis-edge.example.workers.dev",
      ),
    ).toBe(false);
  });
});
