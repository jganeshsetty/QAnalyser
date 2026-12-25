import type {
  ComplianceAuditReport,
  CreateJobResponse,
  DatasetFingerprint,
  DownloadUrlsResponse,
  InitMultipartResponse,
  JobDetailResponse,
  SignPartsResponse,
} from "@qanalysis/contracts";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import worker, { createApp } from "../src/index.js";
import { computeHmacSha256Hex, sha256Hex } from "../src/lib/crypto.js";
import { createJobWithFiles, getJobRowById } from "../src/lib/db.js";
import {
  createMemoryR2Mock,
  createSqliteD1Mock,
  createTestEnv,
  ensureTimingSafeEqualPolyfill,
} from "./mocks.js";

const SHARED_SECRET = "f".repeat(64);
const BASE_URL = "http://localhost:8787";

beforeAll(() => {
  ensureTimingSafeEqualPolyfill();
});

afterEach(() => {
  vi.restoreAllMocks();
});

function createExecutionCtx(): ExecutionContext {
  return {
    waitUntil(promise: Promise<unknown>): void {
      void promise;
    },
    passThroughOnException(): void {
      // Unused in app code
    },
    props: {},
  } as ExecutionContext;
}

async function signCallbackRequest(path: string, payload: unknown, timestampOverride?: number): Promise<Request> {
  const rawBody = JSON.stringify(payload);
  const timestamp = String(timestampOverride ?? Math.floor(Date.now() / 1000));
  const signature = await computeHmacSha256Hex(SHARED_SECRET, timestamp, rawBody);
  return new Request(`${BASE_URL}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-QAnalysis-Timestamp": timestamp,
      "X-QAnalysis-Signature": signature,
    },
    body: rawBody,
  });
}

function makeFingerprint(jobId: string): DatasetFingerprint {
  return {
    schemaVersion: "1.0",
    jobId,
    generatedAt: "2026-12-24T11:00:00.000Z",
    unifiedRowCount: 3,
    unifiedColumnCount: 2,
    totalFiles: 1,
    totalBytes: 42,
    exactDuplicateRowCount: 0,
    exactDuplicateRate: 0,
    qualityScoreBefore: 81.5,
    anomaliesCount: 1,
    piiColumnCount: 1,
    totalPiiMatches: 3,
    schemaDrift: [],
    fileSummaries: [
      {
        fileId: "f1",
        relativePath: "customers.csv",
        format: "csv",
        sizeBytes: 42,
        rowCount: 3,
        columnCount: 2,
        columns: ["email", "name"],
      },
    ],
    columns: [
      {
        name: "email",
        inferredType: "VARCHAR",
        suggestedType: null,
        presentInFiles: 1,
        totalFiles: 1,
        nullCount: 0,
        nullRate: 0,
        disguisedNullCount: 0,
        disguisedNullTokens: [],
        approxDistinct: 3,
        cardinalityRatio: 1,
        whitespaceIssueCount: 0,
        mixedCaseLikelihood: false,
        minLength: 10,
        maxLength: 20,
        numericStats: null,
        piiSignals: [
          {
            piiType: "email",
            matchCount: 3,
            matchRate: 1,
            confidence: "high",
            detectedBy: "regex_and_name",
          },
        ],
        riskLevel: "critical",
        riskReasons: ["Email PII"],
      },
      {
        name: "name",
        inferredType: "VARCHAR",
        suggestedType: null,
        presentInFiles: 1,
        totalFiles: 1,
        nullCount: 0,
        nullRate: 0,
        disguisedNullCount: 0,
        disguisedNullTokens: [],
        approxDistinct: 3,
        cardinalityRatio: 1,
        whitespaceIssueCount: 2,
        mixedCaseLikelihood: false,
        minLength: 3,
        maxLength: 10,
        numericStats: null,
        piiSignals: [],
        riskLevel: "low",
        riskReasons: ["Whitespace"],
      },
    ],
    privacyGuarantee: {
      containsRawRows: false,
      containsSampleValues: false,
      containsPiiLiterals: false,
    },
  };
}

describe("QAnalysis Edge Worker full job lifecycle", () => {
  it("runs create -> auth -> local_dev upload -> manifest hash -> HMAC callbacks -> approve -> download -> delete", async () => {
    const d1 = createSqliteD1Mock();
    const r2 = createMemoryR2Mock();
    const env = createTestEnv({
      db: d1.db,
      bucket: r2.bucket,
      overrides: { WORKER_SHARED_SECRET: SHARED_SECRET },
    });
    const app = createApp();
    const ctx = createExecutionCtx();

    const engineCalls: Array<{ url: string; signature: string | null; timestamp: string | null }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async (input, init) => {
        const headers = new Headers(init?.headers);
        engineCalls.push({
          url: String(input),
          signature: headers.get("X-QAnalysis-Signature"),
          timestamp: headers.get("X-QAnalysis-Timestamp"),
        });
        return new Response(JSON.stringify({ accepted: true }), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    try {
      // 1. Health endpoint matches alignment lock
      const healthRes = await app.fetch(new Request(`${BASE_URL}/api/health`), env, ctx);
      expect(healthRes.status).toBe(200);
      expect(healthRes.headers.get("X-Content-Type-Options")).toBe("nosniff");
      const health = (await healthRes.json()) as Record<string, unknown>;
      expect(health).toEqual({
        status: "ok",
        environment: "development",
        storageMode: "local_dev",
        llmProvider: "none",
        engineConfigured: true,
        freeTierPolicy: {
          r2StorageClass: "Standard",
          activeExpiryHours: 12,
          autoDeleteHours: 24,
          egressCostUsd: 0,
        },
      });

      // 2. CORS preflight exposes ETag and allows X-Job-Token
      const corsRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs`, {
          method: "OPTIONS",
          headers: { Origin: "http://localhost:5173" },
        }),
        env,
        ctx,
      );
      expect(corsRes.status).toBe(204);
      expect(corsRes.headers.get("Access-Control-Allow-Origin")).toBe("http://localhost:5173");
      expect(corsRes.headers.get("Access-Control-Allow-Headers")).toContain("X-Job-Token");
      expect(corsRes.headers.get("Access-Control-Expose-Headers")).toContain("ETag");

      // 3. Create job
      const fileContent = "email,name\na@b.com, Alice \nc@d.com, Bob \n";
      const fileBytes = new TextEncoder().encode(fileContent);
      const createRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            datasetName: "Customers Demo",
            mode: "review_rules",
            files: [
              {
                relativePath: "folder/customers.csv",
                sizeBytes: fileBytes.byteLength,
                contentType: "text/csv",
              },
            ],
          }),
        }),
        env,
        ctx,
      );
      expect(createRes.status).toBe(201);
      const created = (await createRes.json()) as CreateJobResponse;
      const jobId = created.job.id;
      const jobToken = created.jobToken;
      const fileId = created.files[0]?.id ?? "";
      expect(fileId).toBeTruthy();
      expect(created.storageMode).toBe("local_dev");

      // 4. Auth denial without token or wrong token
      const noAuthRes = await app.fetch(new Request(`${BASE_URL}/api/jobs/${jobId}`), env, ctx);
      expect(noAuthRes.status).toBe(401);
      const badAuthRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}`, {
          headers: { Authorization: "Bearer wrong-token" },
        }),
        env,
        ctx,
      );
      expect(badAuthRes.status).toBe(401);

      // 5. Lookup endpoint prevents enumeration
      const lookupRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/lookup`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            credentials: [
              { jobId, jobToken },
              { jobId, jobToken: "0".repeat(64) },
              { jobId: "nonexistent-id", jobToken },
            ],
          }),
        }),
        env,
        ctx,
      );
      expect(lookupRes.status).toBe(200);
      const lookupBody = (await lookupRes.json()) as { jobs: Array<{ id: string }> };
      expect(lookupBody.jobs).toHaveLength(1);
      expect(lookupBody.jobs[0]?.id).toBe(jobId);

      // 6. Init upload
      const initRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/uploads/init`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Job-Token": jobToken,
          },
          body: JSON.stringify({ fileId }),
        }),
        env,
        ctx,
      );
      expect(initRes.status).toBe(200);
      const initBody = (await initRes.json()) as InitMultipartResponse;
      expect(initBody.uploadMode).toBe("local_dev");
      expect(initBody.directPutUrl).toContain(`${BASE_URL}/api/jobs/${jobId}/uploads/local/${fileId}/1`);

      // 7. Sign parts
      const signRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/uploads/sign-parts`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${jobToken}`,
          },
          body: JSON.stringify({ fileId, partNumbers: [1] }),
        }),
        env,
        ctx,
      );
      expect(signRes.status).toBe(200);
      const signBody = (await signRes.json()) as SignPartsResponse;
      expect(signBody.parts[0]?.url).toContain(`${BASE_URL}/api/jobs/${jobId}/uploads/local/${fileId}/1`);

      // 8. Local dev part upload returns quoted ETag header + JSON
      const putRes = await app.fetch(
        new Request(signBody.parts[0]!.url, {
          method: "PUT",
          headers: {
            Authorization: `Bearer ${jobToken}`,
            "Content-Length": String(fileBytes.byteLength),
          },
          body: fileBytes,
        }),
        env,
        ctx,
      );
      expect(putRes.status).toBe(200);
      const etagHeader = putRes.headers.get("ETag");
      expect(etagHeader).toMatch(/^"[a-f0-9]+"$/);
      const putBody = (await putRes.json()) as { partNumber: number; etag: string; sizeBytes: number };
      expect(putBody.partNumber).toBe(1);
      expect(putBody.sizeBytes).toBe(fileBytes.byteLength);

      // 9. Complete upload computes inputManifestSha256 and dispatches signed /v1/jobs/profile
      const completeRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/uploads/complete`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${jobToken}`,
          },
          body: JSON.stringify({
            fileId,
            parts: [{ partNumber: 1, etag: putBody.etag }],
          }),
        }),
        env,
        ctx,
      );
      expect(completeRes.status).toBe(200);
      const completeBody = (await completeRes.json()) as {
        allFilesUploaded: boolean;
        triggered: boolean;
        job: { status: string; inputManifestSha256: string | null };
      };
      expect(completeBody.allFilesUploaded).toBe(true);
      expect(completeBody.triggered).toBe(true);
      expect(completeBody.job.status).toBe("profiling");
      expect(completeBody.job.inputManifestSha256).toMatch(/^[a-f0-9]{64}$/);
      expect(engineCalls).toHaveLength(1);
      expect(engineCalls[0]?.url).toBe("http://engine.local:8000/v1/jobs/profile");
      expect(engineCalls[0]?.signature).toMatch(/^[a-f0-9]{64}$/);

      // 10. HMAC callback security checks: bad signature & stale timestamp rejected
      const badSigRes = await app.fetch(
        new Request(`${BASE_URL}/api/internal/callbacks/progress`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-QAnalysis-Timestamp": String(Math.floor(Date.now() / 1000)),
            "X-QAnalysis-Signature": "0".repeat(64),
          },
          body: JSON.stringify({ jobId, stageProgress: 20, stage: "scan", message: "hack" }),
        }),
        env,
        ctx,
      );
      expect(badSigRes.status).toBe(401);

      const staleReq = await signCallbackRequest(
        "/api/internal/callbacks/progress",
        { jobId, stageProgress: 20, stage: "scan", message: "stale" },
        Math.floor(Date.now() / 1000) - 600,
      );
      const staleRes = await app.fetch(staleReq, env, ctx);
      expect(staleRes.status).toBe(401);

      // 11. Valid progress callback
      const progressReq = await signCallbackRequest("/api/internal/callbacks/progress", {
        jobId,
        status: "profiling",
        stageProgress: 25,
        stage: "profiling",
        level: "info",
        message: "Scanning columns",
      });
      expect((await app.fetch(progressReq, env, ctx)).status).toBe(200);

      // 12. Fingerprint callback triggers Pass 2 deterministic planner -> awaiting_review
      const fpReq = await signCallbackRequest("/api/internal/callbacks/fingerprint", {
        jobId,
        fingerprint: makeFingerprint(jobId),
      });
      const fpRes = await app.fetch(fpReq, env, ctx);
      expect(fpRes.status).toBe(200);
      const fpBody = (await fpRes.json()) as { status: string; plannerSource: string; ruleCount: number };
      expect(fpBody.status).toBe("awaiting_review");
      expect(fpBody.plannerSource).toBe("deterministic_fallback");
      expect(fpBody.ruleCount).toBeGreaterThanOrEqual(2);

      // 13. Recipe approve rejects non-whitelisted op
      const badApproveRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/recipe/approve`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${jobToken}`,
          },
          body: JSON.stringify({
            rules: [{ id: "bad", op: "raw_sql", sql: "DROP TABLE x" }],
          }),
        }),
        env,
        ctx,
      );
      expect(badApproveRes.status).toBe(400);

      // 14. Recipe approve succeeds and dispatches signed /v1/jobs/execute
      const detailRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}?sinceEventId=0`, {
          headers: { Authorization: `Bearer ${jobToken}` },
        }),
        env,
        ctx,
      );
      const detail = (await detailRes.json()) as JobDetailResponse;
      expect(detail.recipe).not.toBeNull();

      const approveRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/recipe/approve`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${jobToken}`,
          },
          body: JSON.stringify({ rules: detail.recipe!.recipe.rules }),
        }),
        env,
        ctx,
      );
      expect(approveRes.status).toBe(200);
      const approveBody = (await approveRes.json()) as {
        approved: true;
        dispatched: boolean;
        recipeSha256: string;
        job: { status: string };
      };
      expect(approveBody.approved).toBe(true);
      expect(approveBody.dispatched).toBe(true);
      expect(approveBody.job.status).toBe("cleaning");
      expect(engineCalls).toHaveLength(2);
      expect(engineCalls[1]?.url).toBe("http://engine.local:8000/v1/jobs/execute");

      // 15. Seed cleaned artifacts & send signed complete callback
      const parquetBytes = new TextEncoder().encode("PAR1-mock-zstd-parquet-PAR1");
      const parquetSha = await sha256Hex(parquetBytes);
      const parquetKey = `clean/${jobId}/part-000.parquet`;
      const reportKey = `artifacts/${jobId}/audit-report.json`;
      await r2.bucket.put(parquetKey, parquetBytes, {
        httpMetadata: { contentType: "application/vnd.apache.parquet" },
      });

      const audit: ComplianceAuditReport = {
        schemaVersion: "1.0",
        jobId,
        datasetName: "Customers Demo",
        generatedAt: "2026-12-24T11:05:00.000Z",
        expiresAt: created.job.expiresAt,
        lineage: {
          algorithm: "SHA-256",
          inputManifestSha256: completeBody.job.inputManifestSha256!,
          recipeSha256: approveBody.recipeSha256,
          outputSha256: parquetSha,
          lineageChainSha256: await sha256Hex("chain"),
        },
        execution: {
          engineVersion: "1.0.0",
          duckdbVersion: "1.2.0",
          memoryLimit: "1536MB",
          outOfCoreSpillUsed: false,
          durationMs: 420,
          plannerSource: "deterministic_fallback",
          llmModel: null,
          llmPromptTokens: 0,
          llmCompletionTokens: 0,
          rawRowsSentToLlm: 0,
        },
        metrics: {
          filesInput: 1,
          bytesInput: fileBytes.byteLength,
          bytesOutputParquet: parquetBytes.byteLength,
          compressionRatio: 1.5,
          rowsInput: 3,
          rowsOutput: 3,
          rowsDeduplicated: 0,
          anomaliesCaught: 1,
          piiFieldsDetected: 1,
          piiValuesMasked: 3,
          qualityScoreBefore: 81.5,
          qualityScoreAfter: 98.0,
          qualityDelta: 16.5,
        },
        qualityGates: [
          {
            gateName: "PII Masked",
            passed: true,
            beforeValue: "3",
            afterValue: "0",
            detail: "All emails hashed",
          },
        ],
        appliedRules: [],
        approvedRules: detail.recipe!.recipe.rules,
        outputFiles: [
          {
            objectKey: parquetKey,
            fileName: "part-000.parquet",
            sizeBytes: parquetBytes.byteLength,
            rowCount: 3,
            sha256: parquetSha,
            compression: "zstd",
          },
        ],
        complianceSummary: "Zero raw rows left storage boundary.",
        storagePolicy: {
          storageClass: "Standard",
          autoDeleteHours: 24,
          egressCostUsd: 0,
        },
      };

      await r2.bucket.put(reportKey, JSON.stringify(audit), {
        httpMetadata: { contentType: "application/json" },
      });

      const doneReq = await signCallbackRequest("/api/internal/callbacks/complete", {
        jobId,
        audit,
        reportObjectKey: reportKey,
      });
      expect((await app.fetch(doneReq, env, ctx)).status).toBe(200);

      // 16. Download URLs + streamed local_dev download proxy
      const dlListRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/downloads`, {
          headers: { Authorization: `Bearer ${jobToken}` },
        }),
        env,
        ctx,
      );
      expect(dlListRes.status).toBe(200);
      const dlList = (await dlListRes.json()) as DownloadUrlsResponse;
      expect(dlList.parquetFiles).toHaveLength(1);

      const fileDlRes = await app.fetch(
        new Request(dlList.parquetFiles[0]!.downloadUrl, {
          headers: { Authorization: `Bearer ${jobToken}` },
        }),
        env,
        ctx,
      );
      expect(fileDlRes.status).toBe(200);
      expect(fileDlRes.headers.get("Content-Disposition")).toContain("attachment;");
      expect(await fileDlRes.text()).toBe("PAR1-mock-zstd-parquet-PAR1");

      // Block path traversal outside job prefix via forged base64url key
      const evilEncoded = btoa("clean/other-job/secret.parquet")
        .replace(/\+/g, "-")
        .replace(/\//g, "_")
        .replace(/=+$/g, "");
      const evilRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}/downloads/local/${evilEncoded}`, {
          headers: { Authorization: `Bearer ${jobToken}` },
        }),
        env,
        ctx,
      );
      expect(evilRes.status).toBe(403);

      // 17. Delete/cancel purges stored R2 objects
      const delRes = await app.fetch(
        new Request(`${BASE_URL}/api/jobs/${jobId}`, {
          method: "DELETE",
          headers: { Authorization: `Bearer ${jobToken}` },
        }),
        env,
        ctx,
      );
      expect(delRes.status).toBe(200);
      const delBody = (await delRes.json()) as {
        jobId: string;
        status: string;
        abortedUploads: number;
        deletedObjects: number;
      };
      expect(delBody.status).toBe("cancelled");
      expect(delBody.deletedObjects).toBeGreaterThanOrEqual(3);
      expect(r2.objects.size).toBe(0);
    } finally {
      d1.close();
    }
  });

  it("refuses STORAGE_MODE=local_dev when ENVIRONMENT=production", async () => {
    const d1 = createSqliteD1Mock();
    const r2 = createMemoryR2Mock();
    const env = createTestEnv({
      db: d1.db,
      bucket: r2.bucket,
      overrides: {
        ENVIRONMENT: "production",
        STORAGE_MODE: "local_dev",
      },
    });
    const app = createApp();
    try {
      const res = await app.fetch(
        new Request(`${BASE_URL}/api/health`),
        env,
        createExecutionCtx(),
      );
      expect(res.status).toBe(500);
      const body = (await res.json()) as { error: { code: string } };
      expect(body.error.code).toBe("FORBIDDEN_STORAGE_MODE");
    } finally {
      d1.close();
    }
  });

  it("enforces cross-origin Vercel ALLOWED_ORIGINS CORS and API-only 404 mode", async () => {
    const d1 = createSqliteD1Mock();
    const r2 = createMemoryR2Mock();
    const env = createTestEnv({
      db: d1.db,
      bucket: r2.bucket,
      overrides: {
        ENVIRONMENT: "production",
        STORAGE_MODE: "r2",
        ALLOWED_ORIGINS: "https://qanalysis-demo.vercel.app,http://localhost:5173,*",
      },
    });
    const app = createApp();
    const ctx = createExecutionCtx();
    try {
      const vercelPreflight = await app.fetch(
        new Request(`${BASE_URL}/api/jobs`, {
          method: "OPTIONS",
          headers: { Origin: "https://qanalysis-demo.vercel.app" },
        }),
        env,
        ctx,
      );
      expect(vercelPreflight.status).toBe(204);
      expect(vercelPreflight.headers.get("Access-Control-Allow-Origin")).toBe(
        "https://qanalysis-demo.vercel.app",
      );
      expect(vercelPreflight.headers.get("Vary")).toBe("Origin");
      expect(vercelPreflight.headers.get("Access-Control-Allow-Headers")).toContain("Authorization");
      expect(vercelPreflight.headers.get("Access-Control-Allow-Headers")).toContain("X-Job-Token");
      expect(vercelPreflight.headers.get("Access-Control-Expose-Headers")).toContain("ETag");

      // Evil origin is denied Access-Control-Allow-Origin even though "*" appeared in config.
      const evilPreflight = await app.fetch(
        new Request(`${BASE_URL}/api/jobs`, {
          method: "OPTIONS",
          headers: { Origin: "https://evil.example.com" },
        }),
        env,
        ctx,
      );
      expect(evilPreflight.headers.get("Access-Control-Allow-Origin")).toBeNull();

      // Actual GET request carries matching CORS header.
      const healthRes = await app.fetch(
        new Request(`${BASE_URL}/api/health`, {
          headers: { Origin: "https://qanalysis-demo.vercel.app" },
        }),
        env,
        ctx,
      );
      expect(healthRes.status).toBe(200);
      expect(healthRes.headers.get("Access-Control-Allow-Origin")).toBe(
        "https://qanalysis-demo.vercel.app",
      );

      // Non-API path returns API-only JSON 404 (no Workers Static Assets binding).
      const spaRes = await app.fetch(new Request(`${BASE_URL}/jobs/123`), env, ctx);
      expect(spaRes.status).toBe(404);
      const spaBody = (await spaRes.json()) as { error: { code: string } };
      expect(spaBody.error.code).toBe("NOT_FOUND");
    } finally {
      d1.close();
    }
  });

  it("purges R2 objects and expires jobs older than 12 hours via hourly scheduled() cron", async () => {
    const d1 = createSqliteD1Mock();
    const r2 = createMemoryR2Mock();
    const env = createTestEnv({ db: d1.db, bucket: r2.bucket });
    const now = new Date("2026-12-24T18:00:00.000Z");
    const oldCreated = new Date(now.getTime() - 13 * 60 * 60 * 1000).toISOString();
    const oldExpires = new Date(now.getTime() - 1 * 60 * 60 * 1000).toISOString();
    const freshCreated = new Date(now.getTime() - 2 * 60 * 60 * 1000).toISOString();
    const freshExpires = new Date(now.getTime() + 10 * 60 * 60 * 1000).toISOString();

    const oldJobId = "job-expired-13h";
    const freshJobId = "job-fresh-2h";

    try {
      await createJobWithFiles(d1.db, {
        id: oldJobId,
        tokenHash: await sha256Hex("t".repeat(64)),
        datasetName: "Old Dataset",
        mode: "auto_apply",
        totalFiles: 1,
        totalBytes: 10,
        inputPrefix: `raw/${oldJobId}/`,
        outputPrefix: `clean/${oldJobId}/`,
        artifactPrefix: `artifacts/${oldJobId}/`,
        expiresAt: oldExpires,
        now: oldCreated,
        files: [
          {
            id: "f-old",
            relativePath: "a.csv",
            fileName: "a.csv",
            contentType: "text/csv",
            fileFormat: "csv",
            sizeBytes: 10,
            partSizeBytes: 8 * 1024 * 1024,
            totalParts: 1,
            objectKey: `raw/${oldJobId}/a.csv`,
            uploadMode: "local_dev",
            clientSha256: null,
          },
        ],
      });
      await createJobWithFiles(d1.db, {
        id: freshJobId,
        tokenHash: await sha256Hex("u".repeat(64)),
        datasetName: "Fresh Dataset",
        mode: "auto_apply",
        totalFiles: 1,
        totalBytes: 10,
        inputPrefix: `raw/${freshJobId}/`,
        outputPrefix: `clean/${freshJobId}/`,
        artifactPrefix: `artifacts/${freshJobId}/`,
        expiresAt: freshExpires,
        now: freshCreated,
        files: [
          {
            id: "f-fresh",
            relativePath: "b.csv",
            fileName: "b.csv",
            contentType: "text/csv",
            fileFormat: "csv",
            sizeBytes: 10,
            partSizeBytes: 8 * 1024 * 1024,
            totalParts: 1,
            objectKey: `raw/${freshJobId}/b.csv`,
            uploadMode: "local_dev",
            clientSha256: null,
          },
        ],
      });

      await r2.bucket.put(`raw/${oldJobId}/a.csv`, "old-raw");
      await r2.bucket.put(`clean/${oldJobId}/part-000.parquet`, "old-clean");
      await r2.bucket.put(`artifacts/${oldJobId}/audit-report.json`, "{}");
      await r2.bucket.put(`raw/${freshJobId}/b.csv`, "fresh-raw");
      await r2.bucket.put(`clean/${freshJobId}/part-000.parquet`, "fresh-clean");

      let waitPromise: Promise<unknown> | null = null;
      const ctx = {
        waitUntil(p: Promise<unknown>): void {
          waitPromise = p;
        },
        passThroughOnException(): void {
          // unused
        },
        props: {},
      } as ExecutionContext;

      worker.scheduled(
        { cron: "0 * * * *", scheduledTime: now.getTime(), noRetry: () => {} } as ScheduledController,
        env,
        ctx,
      );
      expect(waitPromise).not.toBeNull();
      await waitPromise;

      expect(r2.objects.has(`raw/${oldJobId}/a.csv`)).toBe(false);
      expect(r2.objects.has(`clean/${oldJobId}/part-000.parquet`)).toBe(false);
      expect(r2.objects.has(`artifacts/${oldJobId}/audit-report.json`)).toBe(false);
      expect(r2.objects.has(`raw/${freshJobId}/b.csv`)).toBe(true);
      expect(r2.objects.has(`clean/${freshJobId}/part-000.parquet`)).toBe(true);

      const oldRow = await getJobRowById(d1.db, oldJobId);
      const freshRow = await getJobRowById(d1.db, freshJobId);
      expect(oldRow?.status).toBe("expired");
      expect(freshRow?.status).toBe("created");
    } finally {
      d1.close();
    }
  });
});
