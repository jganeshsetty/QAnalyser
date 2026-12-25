/**
 * Worker bindings and environment variable declarations matching wrangler.jsonc.
 * API-only + Cron Worker (frontend is deployed separately on Vercel).
 * Note: Run `npm run cf-typegen --workspace=@qanalysis/edge` (`wrangler types`)
 * after installing dependencies and whenever wrangler.jsonc bindings change.
 */
export interface Env {
  // Cloudflare resource bindings
  DB: D1Database;
  DATASETS_BUCKET: R2Bucket;

  // Non-secret vars (declared in wrangler.jsonc)
  ENVIRONMENT: string;
  STORAGE_MODE: string;
  ALLOWED_ORIGINS?: string;
  APP_ORIGIN?: string;
  R2_BUCKET_NAME: string;
  LLM_PROVIDER: string;
  LLM_MODEL: string;
  LLM_BASE_URL?: string;
  LLM_MAX_FINGERPRINT_BYTES: string;
  LLM_MAX_OUTPUT_TOKENS: string;
  ENGINE_BASE_URL: string;
  ENGINE_DISPATCH_TIMEOUT_MS: string;

  // Secrets (injected via `wrangler secret put` or local .dev.vars; never in wrangler.jsonc)
  R2_ACCOUNT_ID?: string;
  R2_ACCESS_KEY_ID?: string;
  R2_SECRET_ACCESS_KEY?: string;
  R2_ENDPOINT_URL?: string;
  WORKER_SHARED_SECRET?: string;
  LLM_API_KEY?: string;
  EDGE_CALLBACK_BASE_URL?: string;
}

export interface AppVariables {
  requestId: string;
  verifiedRawBody?: string;
}

export interface AppEnv {
  Bindings: Env;
  Variables: AppVariables;
}
