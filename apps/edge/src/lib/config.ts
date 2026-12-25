import type { Env } from "../env.js";

export type StorageMode = "r2" | "local_dev";
export type LlmProvider = "groq" | "gemini" | "openai_compatible" | "none";

export class ConfigError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "ConfigError";
    this.code = code;
  }
}

export function isProduction(env: Env): boolean {
  return env.ENVIRONMENT.trim().toLowerCase() === "production";
}

export function resolveStorageMode(env: Env): StorageMode {
  const mode = env.STORAGE_MODE.trim().toLowerCase();
  if (mode !== "r2" && mode !== "local_dev") {
    throw new ConfigError(
      "INVALID_STORAGE_MODE",
      `Unsupported STORAGE_MODE: must be "r2" or "local_dev"`,
    );
  }
  if (isProduction(env) && mode === "local_dev") {
    throw new ConfigError(
      "FORBIDDEN_STORAGE_MODE",
      "STORAGE_MODE=local_dev is strictly forbidden when ENVIRONMENT=production",
    );
  }
  return mode;
}

export function resolveLlmProvider(env: Env): LlmProvider {
  const provider = env.LLM_PROVIDER.trim().toLowerCase();
  if (
    provider === "groq" ||
    provider === "gemini" ||
    provider === "openai_compatible" ||
    provider === "none"
  ) {
    return provider;
  }
  return "none";
}

export function parseBoundedInt(
  raw: string | undefined,
  fallback: number,
  min: number,
  max: number,
): number {
  if (!raw) return fallback;
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || Number.isNaN(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

function normalizeOrigin(raw: string): string | null {
  const trimmed = raw.trim().replace(/\/+$/, "");
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
}

export function getAllowedOrigins(env: Env): Set<string> {
  const origins = new Set<string>();
  const rawList = [env.ALLOWED_ORIGINS ?? "", env.APP_ORIGIN ?? ""]
    .join(",")
    .split(",");

  for (const entry of rawList) {
    const trimmed = entry.trim();
    if (!trimmed) continue;
    if (trimmed === "*") {
      // Never permit wildcard CORS in production.
      if (!isProduction(env)) {
        origins.add("http://localhost:5173");
        origins.add("http://127.0.0.1:5173");
      }
      continue;
    }
    const normalized = normalizeOrigin(trimmed);
    if (normalized) {
      origins.add(normalized);
    }
  }

  if (!isProduction(env)) {
    origins.add("http://localhost:5173");
    origins.add("http://127.0.0.1:5173");
  }
  return origins;
}

export function resolveEngineBaseUrl(env: Env): string {
  const raw = env.ENGINE_BASE_URL.trim().replace(/\/+$/, "");
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new ConfigError("INVALID_ENGINE_URL", "ENGINE_BASE_URL must be a valid URL");
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    throw new ConfigError("INVALID_ENGINE_URL", "ENGINE_BASE_URL must use http or https");
  }
  return raw;
}

export function resolveCallbackBaseUrl(env: Env, requestOrigin: string): string {
  const configured = env.EDGE_CALLBACK_BASE_URL?.trim().replace(/\/+$/, "");
  const base = configured || requestOrigin.replace(/\/+$/, "");
  return base.endsWith("/api") ? base : `${base}/api`;
}
