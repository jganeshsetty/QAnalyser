const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"] as const;

export function formatBytes(bytes: number | null | undefined, decimals = 1): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) {
    return "—";
  }
  if (bytes === 0) return "0 B";
  const k = 1024;
  const dm = Math.max(0, decimals);
  const idx = Math.min(
    BYTE_UNITS.length - 1,
    Math.floor(Math.log(bytes) / Math.log(k)),
  );
  const value = bytes / Math.pow(k, idx);
  const unit = BYTE_UNITS[idx] ?? "B";
  const formatted = idx === 0 ? Math.round(value).toString() : value.toFixed(value >= 100 ? 0 : dm);
  return `${formatted} ${unit}`;
}

export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return new Intl.NumberFormat("en-US").format(Math.round(value));
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) {
    return "—";
  }
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const totalSeconds = ms / 1000;
  if (totalSeconds < 60) return `${totalSeconds.toFixed(totalSeconds < 10 ? 1 : 0)} s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = Math.floor(totalSeconds % 60);
  if (minutes < 60) return `${minutes}m ${seconds.toString().padStart(2, "0")}s`;
  const hours = Math.floor(minutes / 60);
  const remMin = minutes % 60;
  return `${hours}h ${remMin}m`;
}

export function formatPercent(
  ratio: number | null | undefined,
  decimals = 1,
): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) {
    return "—";
  }
  return `${(ratio * 100).toFixed(decimals)}%`;
}

export function formatScore(score: number | null | undefined): string {
  if (score === null || score === undefined || !Number.isFinite(score)) {
    return "—";
  }
  return score.toFixed(1);
}

export function formatNumberCompact(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  if (Math.abs(value) >= 1_000_000) {
    return `${(value / 1_000_000).toFixed(2)}M`;
  }
  if (Math.abs(value) >= 10_000) {
    return `${(value / 1_000).toFixed(1)}k`;
  }
  if (Number.isInteger(value)) return formatCount(value);
  return value.toFixed(2);
}

export function formatRelativeTime(isoDate: string, nowMs = Date.now()): string {
  const targetMs = Date.parse(isoDate);
  if (!Number.isFinite(targetMs)) return "—";
  const diffSec = Math.round((nowMs - targetMs) / 1000);
  const absSec = Math.abs(diffSec);
  const future = diffSec < 0;

  let label: string;
  if (absSec < 10) return "just now";
  if (absSec < 60) label = `${absSec}s`;
  else if (absSec < 3600) label = `${Math.floor(absSec / 60)}m`;
  else if (absSec < 86400) label = `${Math.floor(absSec / 3600)}h`;
  else label = `${Math.floor(absSec / 86400)}d`;

  return future ? `in ${label}` : `${label} ago`;
}

export function truncateHash(
  hash: string | null | undefined,
  prefixLen = 8,
  suffixLen = 6,
): string {
  if (!hash) return "—";
  if (hash.length <= prefixLen + suffixLen + 3) return hash;
  return `${hash.slice(0, prefixLen)}…${hash.slice(-suffixLen)}`;
}

export function formatTimestamp(isoDate: string): string {
  const d = new Date(isoDate);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatThroughput(bytesPerSecond: number): string {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond <= 0) {
    return "0 MB/s";
  }
  const mb = bytesPerSecond / (1024 * 1024);
  if (mb >= 1) return `${mb.toFixed(mb >= 100 ? 0 : 1)} MB/s`;
  const kb = bytesPerSecond / 1024;
  return `${kb.toFixed(0)} KB/s`;
}

export function formatRatio(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio) || ratio <= 0) {
    return "—";
  }
  return `${ratio.toFixed(ratio >= 10 ? 1 : 2)}×`;
}
