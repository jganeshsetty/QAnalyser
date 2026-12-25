import { Hono } from "hono";
import type { AppEnv, Env } from "./env.js";
import {
  ConfigError,
  getAllowedOrigins,
  resolveLlmProvider,
  resolveStorageMode,
} from "./lib/config.js";
import { applySecurityHeaders, jsonError, logJson } from "./lib/http.js";
import { ACTIVE_EXPIRY_HOURS, runScheduledExpiryCleanup } from "./lib/r2-cleanup.js";
import { callbacksRouter } from "./routes/callbacks.js";
import { downloadsRouter } from "./routes/downloads.js";
import { jobsRouter } from "./routes/jobs.js";
import { uploadsRouter } from "./routes/uploads.js";

export function createApp(): Hono<AppEnv> {
  const app = new Hono<AppEnv>();

  app.use("/api/*", async (c, next) => {
    const requestId = crypto.randomUUID();
    c.set("requestId", requestId);

    const requestOrigin = c.req.header("Origin");
    const allowedOrigins = getAllowedOrigins(c.env);
    const originAllowed = requestOrigin !== undefined && allowedOrigins.has(requestOrigin);

    if (c.req.method === "OPTIONS") {
      const headers = new Headers();
      applySecurityHeaders(headers);
      if (originAllowed && requestOrigin) {
        headers.set("Access-Control-Allow-Origin", requestOrigin);
        headers.set("Vary", "Origin");
      }
      headers.set("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS");
      headers.set(
        "Access-Control-Allow-Headers",
        "Authorization, X-Job-Token, Content-Type, X-QAnalysis-Timestamp, X-QAnalysis-Signature",
      );
      headers.set("Access-Control-Expose-Headers", "ETag, Content-Length, Content-Disposition");
      headers.set("Access-Control-Max-Age", "3600");
      return new Response(null, { status: 204, headers });
    }

    await next();

    applySecurityHeaders(c.res.headers);
    c.res.headers.set("X-Request-Id", requestId);
    if (originAllowed && requestOrigin) {
      c.res.headers.set("Access-Control-Allow-Origin", requestOrigin);
      c.res.headers.set("Vary", "Origin");
      c.res.headers.set(
        "Access-Control-Expose-Headers",
        "ETag, Content-Length, Content-Disposition",
      );
    }
  });

  app.onError((error, c) => {
    const requestId = c.get("requestId") ?? crypto.randomUUID();
    if (error instanceof ConfigError) {
      logJson("error", "config_error", {
        requestId,
        code: error.code,
        message: error.message,
        path: c.req.path,
      });
      return jsonError(c, 500, error.code, error.message);
    }

    logJson("error", "unhandled_error", {
      requestId,
      path: c.req.path,
      method: c.req.method,
      error: error instanceof Error ? error.message : String(error),
    });
    return jsonError(c, 500, "INTERNAL_ERROR", "An unexpected internal error occurred");
  });

  app.get("/", (c) =>
    c.json({
      service: "qanalysis-edge",
      mode: "api-only",
      status: "ok",
    }),
  );

  app.get("/api/health", (c) => {
    const storageMode = resolveStorageMode(c.env);
    const llmProvider = resolveLlmProvider(c.env);
    const engineConfigured =
      Boolean(c.env.ENGINE_BASE_URL?.trim()) && Boolean(c.env.WORKER_SHARED_SECRET?.trim());

    return c.json({
      status: "ok",
      environment: c.env.ENVIRONMENT,
      storageMode,
      llmProvider,
      engineConfigured,
      freeTierPolicy: {
        r2StorageClass: "Standard",
        activeExpiryHours: ACTIVE_EXPIRY_HOURS,
        autoDeleteHours: 24,
        egressCostUsd: 0,
      },
    });
  });

  app.route("/api/jobs", jobsRouter);
  app.route("/api/jobs/:jobId/uploads", uploadsRouter);
  app.route("/api/jobs/:jobId/downloads", downloadsRouter);
  app.route("/api/internal/callbacks", callbacksRouter);

  app.all("/api/*", (c) => jsonError(c, 404, "NOT_FOUND", "API endpoint not found"));
  app.all("*", (c) => jsonError(c, 404, "NOT_FOUND", "API-only Worker; frontend is served via Vercel"));

  return app;
}

const app = createApp();

export default {
  fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    return Promise.resolve(app.fetch(request, env, ctx));
  },
  scheduled(controller: ScheduledController, env: Env, ctx: ExecutionContext): void {
    const scheduledTime = Number.isFinite(controller.scheduledTime)
      ? new Date(controller.scheduledTime)
      : new Date();
    ctx.waitUntil(runScheduledExpiryCleanup(env, scheduledTime));
  },
} satisfies ExportedHandler<Env>;
