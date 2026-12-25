import type { Context } from "hono";
import type { ContentfulStatusCode } from "hono/utils/http-status";
import type { ZodType } from "zod";
import type { AppEnv } from "../env.js";
import { verifyBearerTokenConstantTime } from "./crypto.js";
import { getJobRowById, type JobRow } from "./db.js";

export const SECURITY_HEADERS: Readonly<Record<string, string>> = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "X-Frame-Options": "DENY",
};

export const DEFAULT_MAX_JSON_BYTES = 1024 * 1024; // 1 MiB

export function applySecurityHeaders(headers: Headers): void {
  for (const [key, value] of Object.entries(SECURITY_HEADERS)) {
    headers.set(key, value);
  }
}

export function logJson(
  level: "info" | "warn" | "error",
  event: string,
  fields: Record<string, unknown>,
): void {
  const payload = JSON.stringify({
    level,
    event,
    timestamp: new Date().toISOString(),
    ...fields,
  });
  if (level === "error") {
    console.error(payload);
  } else if (level === "warn") {
    console.warn(payload);
  } else {
    console.log(payload);
  }
}

export function jsonError(
  c: Context<AppEnv>,
  status: ContentfulStatusCode,
  code: string,
  message: string,
  details?: unknown,
): Response {
  const body: Record<string, unknown> = {
    error: {
      code,
      message,
      requestId: c.get("requestId"),
    },
  };
  if (details !== undefined) {
    (body.error as Record<string, unknown>).details = details;
  }
  return c.json(body, status);
}

/**
 * Reads a bounded UTF-8 text body incrementally to prevent unbounded memory growth.
 */
export async function readBoundedText(
  request: Request,
  maxBytes: number,
): Promise<{ ok: true; text: string; byteLength: number } | { ok: false; code: string; message: string }> {
  const contentLengthHeader = request.headers.get("Content-Length");
  if (contentLengthHeader) {
    const declared = Number.parseInt(contentLengthHeader, 10);
    if (Number.isFinite(declared) && declared > maxBytes) {
      return {
        ok: false,
        code: "PAYLOAD_TOO_LARGE",
        message: `Request body exceeds maximum allowed size of ${maxBytes} bytes`,
      };
    }
  }

  const body = request.body;
  if (!body) {
    return { ok: true, text: "", byteLength: 0 };
  }

  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      totalBytes += value.byteLength;
      if (totalBytes > maxBytes) {
        await reader.cancel("payload_too_large");
        return {
          ok: false,
          code: "PAYLOAD_TOO_LARGE",
          message: `Request body exceeds maximum allowed size of ${maxBytes} bytes`,
        };
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return {
    ok: true,
    text: new TextDecoder().decode(combined),
    byteLength: totalBytes,
  };
}

export async function parseBoundedJson<T>(
  c: Context<AppEnv>,
  schema: ZodType<T>,
  maxBytes = DEFAULT_MAX_JSON_BYTES,
): Promise<{ ok: true; data: T } | { ok: false; response: Response }> {
  const bodyResult = await readBoundedText(c.req.raw, maxBytes);
  if (!bodyResult.ok) {
    return {
      ok: false,
      response: jsonError(c, 413, bodyResult.code, bodyResult.message),
    };
  }

  let parsedRaw: unknown;
  try {
    parsedRaw = JSON.parse(bodyResult.text);
  } catch {
    return {
      ok: false,
      response: jsonError(c, 400, "INVALID_JSON", "Request body must be valid JSON"),
    };
  }

  const result = schema.safeParse(parsedRaw);
  if (!result.success) {
    return {
      ok: false,
      response: jsonError(
        c,
        400,
        "VALIDATION_ERROR",
        "Request payload failed schema validation",
        result.error.issues.slice(0, 10).map((issue) => ({
          path: issue.path.join("."),
          message: issue.message,
        })),
      ),
    };
  }

  return { ok: true, data: result.data };
}

export async function authorizeJobRequest(
  c: Context<AppEnv>,
  jobId: string,
): Promise<{ ok: true; job: JobRow } | { ok: false; response: Response }> {
  const job = await getJobRowById(c.env.DB, jobId);
  if (!job) {
    return {
      ok: false,
      response: jsonError(c, 401, "UNAUTHORIZED", "Invalid job ID or access token"),
    };
  }

  const authorized = await verifyBearerTokenConstantTime(
    c.req.header("Authorization") ?? null,
    job.token_hash,
    c.req.header("X-Job-Token") ?? null,
  );
  if (!authorized) {
    return {
      ok: false,
      response: jsonError(c, 401, "UNAUTHORIZED", "Invalid job ID or access token"),
    };
  }

  return { ok: true, job };
}

export function sanitizeDownloadFileName(rawName: string): string {
  const base = rawName.replace(/\\/g, "/").split("/").pop() ?? "download";
  const cleaned = base
    .replace(/[\x00-\x1f\x7f"\\;]/g, "_")
    .trim();
  return cleaned.length > 0 ? cleaned.slice(0, 180) : "download";
}

export function buildAttachmentContentDisposition(rawName: string): string {
  const safe = sanitizeDownloadFileName(rawName);
  const asciiFallback = safe.replace(/[^\x20-\x7e]/g, "_");
  return `attachment; filename="${asciiFallback}"; filename*=UTF-8''${encodeURIComponent(safe)}`;
}

export function isObjectKeyWithinPrefix(objectKey: string, allowedPrefix: string): boolean {
  if (!objectKey || objectKey.includes("\\") || objectKey.includes("\x00")) {
    return false;
  }
  const normalizedPrefix = allowedPrefix.endsWith("/")
    ? allowedPrefix
    : `${allowedPrefix}/`;
  if (!objectKey.startsWith(normalizedPrefix)) {
    return false;
  }
  const remainder = objectKey.slice(normalizedPrefix.length);
  if (!remainder) return false;
  const segments = remainder.split("/");
  return segments.every((seg) => seg.length > 0 && seg !== "." && seg !== "..");
}
