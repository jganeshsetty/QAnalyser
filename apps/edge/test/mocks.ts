import { timingSafeEqual as nodeTimingSafeEqual } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync, type SQLInputValue } from "node:sqlite";
import type { Env } from "../src/env.js";
import { sha256Hex } from "../src/lib/crypto.js";

/**
 * Polyfills Cloudflare Workers' crypto.subtle.timingSafeEqual inside Node.js
 * Vitest runtime using node:crypto's real constant-time timingSafeEqual so
 * production src/ code stays 100% pure Web Crypto API.
 */
export function ensureTimingSafeEqualPolyfill(): void {
  const subtle = crypto.subtle as SubtleCrypto & {
    timingSafeEqual?: (a: ArrayBuffer | ArrayBufferView, b: ArrayBuffer | ArrayBufferView) => boolean;
  };
  if (typeof subtle.timingSafeEqual !== "function") {
    subtle.timingSafeEqual = (a, b) => {
      const viewA = a instanceof ArrayBuffer ? new Uint8Array(a) : new Uint8Array(a.buffer, a.byteOffset, a.byteLength);
      const viewB = b instanceof ArrayBuffer ? new Uint8Array(b) : new Uint8Array(b.buffer, b.byteOffset, b.byteLength);
      if (viewA.byteLength !== viewB.byteLength) return false;
      return nodeTimingSafeEqual(viewA, viewB);
    };
  }
}

function toSqlValue(value: unknown): SQLInputValue {
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "number" || typeof value === "string" || typeof value === "bigint") {
    return value;
  }
  if (value instanceof Uint8Array) return value;
  return JSON.stringify(value);
}

class MockD1PreparedStatement {
  readonly sql: string;
  readonly values: SQLInputValue[];
  private readonly sqlite: DatabaseSync;

  constructor(sqlite: DatabaseSync, sql: string, values: SQLInputValue[] = []) {
    this.sqlite = sqlite;
    this.sql = sql;
    this.values = values;
  }

  bind(...values: unknown[]): D1PreparedStatement {
    return new MockD1PreparedStatement(
      this.sqlite,
      this.sql,
      values.map(toSqlValue),
    ) as D1PreparedStatement;
  }

  async first<T = unknown>(colName?: string): Promise<T | null> {
    const stmt = this.sqlite.prepare(this.sql);
    const row = stmt.get(...this.values);
    if (!row) return null;
    if (colName !== undefined) {
      return (row[colName] as T) ?? null;
    }
    return row as T;
  }

  async all<T = Record<string, unknown>>(): Promise<D1Result<T>> {
    const stmt = this.sqlite.prepare(this.sql);
    const rows = stmt.all(...this.values) as T[];
    return {
      results: rows,
      success: true,
      meta: {
        duration: 0,
        size_after: 0,
        rows_read: rows.length,
        rows_written: 0,
        last_row_id: 0,
        changed_db: false,
        changes: 0,
        served_by: "node-sqlite-mock",
      },
    } as D1Result<T>;
  }

  async run<T = Record<string, unknown>>(): Promise<D1Result<T>> {
    const stmt = this.sqlite.prepare(this.sql);
    const info = stmt.run(...this.values);
    return {
      results: [] as T[],
      success: true,
      meta: {
        duration: 0,
        size_after: 0,
        rows_read: 0,
        rows_written: Number(info.changes),
        last_row_id: Number(info.lastInsertRowid),
        changed_db: Number(info.changes) > 0,
        changes: Number(info.changes),
        served_by: "node-sqlite-mock",
      },
    } as D1Result<T>;
  }

  raw<T = unknown[]>(options: { columnNames: true }): Promise<[string[], ...T[]]>;
  raw<T = unknown[]>(options?: { columnNames?: false }): Promise<T[]>;
  async raw<T = unknown[]>(
    options?: { columnNames?: boolean },
  ): Promise<T[] | [string[], ...T[]]> {
    const rows = this.sqlite.prepare(this.sql).all(...this.values);
    const values = rows.map((row) => Object.values(row)) as T[];
    if (options?.columnNames) {
      const first = rows[0];
      const names = first ? Object.keys(first) : [];
      return [names, ...values];
    }
    return values;
  }
}

export interface SqliteD1Harness {
  db: D1Database;
  close: () => void;
}

export function createSqliteD1Mock(): SqliteD1Harness {
  const sqlite = new DatabaseSync(":memory:");
  const migrationUrl = new URL("../../../cloudflare/migrations/0001_initial.sql", import.meta.url);
  const schemaSql = readFileSync(migrationUrl, "utf8");
  sqlite.exec(schemaSql);

  const db = {
    prepare(query: string): D1PreparedStatement {
      return new MockD1PreparedStatement(sqlite, query) as D1PreparedStatement;
    },
    async batch<T = unknown>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]> {
      sqlite.exec("BEGIN");
      const results: D1Result<T>[] = [];
      try {
        for (const stmt of statements) {
          results.push(await stmt.run<T>());
        }
        sqlite.exec("COMMIT");
      } catch (error) {
        sqlite.exec("ROLLBACK");
        throw error;
      }
      return results;
    },
    async exec(query: string): Promise<D1ExecResult> {
      sqlite.exec(query);
      return { count: 1, duration: 0 };
    },
    async dump(): Promise<ArrayBuffer> {
      return new ArrayBuffer(0);
    },
    withSession(): D1DatabaseSession {
      throw new Error("Sessions not implemented in mock");
    },
  } as D1Database;

  return {
    db,
    close: () => sqlite.close(),
  };
}

interface StoredObject {
  data: Uint8Array;
  etag: string;
  contentType?: string;
  uploaded: Date;
}

async function readStreamToBytes(body: unknown): Promise<Uint8Array> {
  if (body === null || body === undefined) return new Uint8Array(0);
  if (typeof body === "string") return new TextEncoder().encode(body);
  if (body instanceof Uint8Array) {
    const copy = new Uint8Array(body.byteLength);
    copy.set(body);
    return copy;
  }
  if (body instanceof ArrayBuffer) return new Uint8Array(body.slice(0));
  if (ArrayBuffer.isView(body)) {
    const copy = new Uint8Array(body.byteLength);
    copy.set(new Uint8Array(body.buffer, body.byteOffset, body.byteLength));
    return copy;
  }
  if (typeof Blob !== "undefined" && body instanceof Blob) {
    return new Uint8Array(await body.arrayBuffer());
  }
  if (typeof ReadableStream !== "undefined" && body instanceof ReadableStream) {
    const reader = (body as ReadableStream<Uint8Array>).getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      total += value.byteLength;
    }
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return merged;
  }
  throw new Error("Unsupported R2 mock body type");
}

function makeR2Object(key: string, stored: StoredObject): R2Object {
  return {
    key,
    version: "1",
    size: stored.data.byteLength,
    etag: stored.etag,
    httpEtag: `"${stored.etag}"`,
    checksums: { toJSON: () => ({}) },
    uploaded: stored.uploaded,
    httpMetadata: stored.contentType ? { contentType: stored.contentType } : {},
    customMetadata: {},
    storageClass: "Standard",
    ssecKeyMd5: undefined,
    writeHttpMetadata(headers: Headers): void {
      if (stored.contentType) {
        headers.set("Content-Type", stored.contentType);
      }
    },
  } as R2Object;
}

export interface MemoryR2Harness {
  bucket: R2Bucket;
  objects: Map<string, StoredObject>;
  abortedUploadIds: string[];
}

export function createMemoryR2Mock(): MemoryR2Harness {
  const objects = new Map<string, StoredObject>();
  const multipartParts = new Map<string, Map<number, Uint8Array>>();
  const abortedUploadIds: string[] = [];

  const makeUpload = (key: string, uploadId: string, contentType?: string): R2MultipartUpload => ({
    key,
    uploadId,
    async uploadPart(partNumber: number, value: unknown): Promise<R2UploadedPart> {
      const bytes = await readStreamToBytes(value);
      let partMap = multipartParts.get(uploadId);
      if (!partMap) {
        partMap = new Map<number, Uint8Array>();
        multipartParts.set(uploadId, partMap);
      }
      partMap.set(partNumber, bytes);
      const etag = (await sha256Hex(bytes)).slice(0, 32);
      return { partNumber, etag };
    },
    async abort(): Promise<void> {
      abortedUploadIds.push(uploadId);
      multipartParts.delete(uploadId);
    },
    async complete(uploadedParts: R2UploadedPart[]): Promise<R2Object> {
      const partMap = multipartParts.get(uploadId) ?? new Map<number, Uint8Array>();
      const ordered = [...uploadedParts].sort((a, b) => a.partNumber - b.partNumber);
      const buffers = ordered.map((part) => partMap.get(part.partNumber) ?? new Uint8Array(0));
      const total = buffers.reduce((sum, buf) => sum + buf.byteLength, 0);
      const merged = new Uint8Array(total);
      let offset = 0;
      for (const buf of buffers) {
        merged.set(buf, offset);
        offset += buf.byteLength;
      }
      const etag = (await sha256Hex(merged)).slice(0, 32);
      const stored: StoredObject = { data: merged, etag, contentType, uploaded: new Date() };
      objects.set(key, stored);
      multipartParts.delete(uploadId);
      return makeR2Object(key, stored);
    },
  });

  const bucket = {
    async put(key: string, value: unknown, options?: R2PutOptions): Promise<R2Object> {
      const data = await readStreamToBytes(value);
      const etag = (await sha256Hex(data)).slice(0, 32);
      const meta = options?.httpMetadata as R2HTTPMetadata | undefined;
      const stored: StoredObject = {
        data,
        etag,
        contentType: meta?.contentType,
        uploaded: new Date(),
      };
      objects.set(key, stored);
      return makeR2Object(key, stored);
    },
    async head(key: string): Promise<R2Object | null> {
      const stored = objects.get(key);
      return stored ? makeR2Object(key, stored) : null;
    },
    async get(key: string): Promise<R2ObjectBody | null> {
      const stored = objects.get(key);
      if (!stored) return null;
      const base = makeR2Object(key, stored);
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(stored.data.slice());
          controller.close();
        },
      });
      return {
        ...base,
        body,
        bodyUsed: false,
        async arrayBuffer(): Promise<ArrayBuffer> {
          return stored.data.slice().buffer;
        },
        async bytes(): Promise<Uint8Array> {
          return stored.data.slice();
        },
        async text(): Promise<string> {
          return new TextDecoder().decode(stored.data);
        },
        async json<T>(): Promise<T> {
          return JSON.parse(new TextDecoder().decode(stored.data)) as T;
        },
        async blob(): Promise<Blob> {
          return new Blob([stored.data.slice()]);
        },
      } as R2ObjectBody;
    },
    async delete(keys: string | string[]): Promise<void> {
      const list = Array.isArray(keys) ? keys : [keys];
      for (const key of list) {
        objects.delete(key);
      }
    },
    async list(options?: R2ListOptions): Promise<R2Objects> {
      const prefix = options?.prefix ?? "";
      const limit = options?.limit ?? 1000;
      const matching = [...objects.entries()]
        .filter(([key]) => key.startsWith(prefix))
        .sort(([a], [b]) => a.localeCompare(b))
        .slice(0, limit)
        .map(([key, stored]) => makeR2Object(key, stored));
      return {
        objects: matching,
        truncated: false,
        delimitedPrefixes: [],
      };
    },
    async createMultipartUpload(key: string, options?: R2MultipartOptions): Promise<R2MultipartUpload> {
      const uploadId = `mp-${crypto.randomUUID()}`;
      const meta = options?.httpMetadata as R2HTTPMetadata | undefined;
      multipartParts.set(uploadId, new Map<number, Uint8Array>());
      return makeUpload(key, uploadId, meta?.contentType);
    },
    resumeMultipartUpload(key: string, uploadId: string): R2MultipartUpload {
      return makeUpload(key, uploadId);
    },
  } as R2Bucket;

  return { bucket, objects, abortedUploadIds };
}

export function createTestEnv(params: {
  db: D1Database;
  bucket: R2Bucket;
  overrides?: Partial<Env>;
}): Env {
  return {
    DB: params.db,
    DATASETS_BUCKET: params.bucket,
    ENVIRONMENT: "development",
    STORAGE_MODE: "local_dev",
    ALLOWED_ORIGINS: "http://localhost:5173,https://qanalysis-demo.vercel.app",
    R2_BUCKET_NAME: "qanalysis-temp-datasets",
    LLM_PROVIDER: "none",
    LLM_MODEL: "llama-3.3-70b-versatile",
    LLM_MAX_FINGERPRINT_BYTES: "24000",
    LLM_MAX_OUTPUT_TOKENS: "2048",
    ENGINE_BASE_URL: "http://engine.local:8000",
    ENGINE_DISPATCH_TIMEOUT_MS: "5000",
    WORKER_SHARED_SECRET: "a".repeat(64),
    ...params.overrides,
  };
}
