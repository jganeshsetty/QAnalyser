import { AwsClient } from "aws4fetch";
import type { Env } from "../env.js";
import { ConfigError } from "./config.js";
import { buildAttachmentContentDisposition } from "./http.js";

const DEFAULT_UPLOAD_TTL_SECONDS = 3600;
const DEFAULT_DOWNLOAD_TTL_SECONDS = 900;
const MIN_PRESIGN_TTL_SECONDS = 60;
const MAX_PRESIGN_TTL_SECONDS = 86_400;

export interface R2SignerConfig {
  endpointUrl: string;
  bucketName: string;
  accessKeyId: string;
  secretAccessKey: string;
}

function clampTtl(seconds: number): number {
  if (!Number.isFinite(seconds)) return DEFAULT_DOWNLOAD_TTL_SECONDS;
  return Math.min(MAX_PRESIGN_TTL_SECONDS, Math.max(MIN_PRESIGN_TTL_SECONDS, Math.floor(seconds)));
}

function encodeObjectKey(objectKey: string): string {
  return objectKey
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

export function resolveR2SignerConfig(env: Env): R2SignerConfig {
  const bucketName = env.R2_BUCKET_NAME.trim();
  const accessKeyId = env.R2_ACCESS_KEY_ID?.trim() ?? "";
  const secretAccessKey = env.R2_SECRET_ACCESS_KEY?.trim() ?? "";
  const explicitEndpoint = env.R2_ENDPOINT_URL?.trim().replace(/\/+$/, "");
  const accountId = env.R2_ACCOUNT_ID?.trim() ?? "";

  if (!bucketName) {
    throw new ConfigError("R2_BUCKET_MISSING", "R2_BUCKET_NAME is not configured");
  }
  if (!accessKeyId || !secretAccessKey) {
    throw new ConfigError(
      "R2_CREDENTIALS_MISSING",
      "R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY secrets are required for r2 storage mode",
    );
  }

  const endpointUrl =
    explicitEndpoint || (accountId ? `https://${accountId}.r2.cloudflarestorage.com` : "");
  if (!endpointUrl) {
    throw new ConfigError(
      "R2_ENDPOINT_MISSING",
      "R2_ENDPOINT_URL or R2_ACCOUNT_ID is required for r2 storage mode",
    );
  }

  let parsed: URL;
  try {
    parsed = new URL(endpointUrl);
  } catch {
    throw new ConfigError("R2_ENDPOINT_INVALID", "R2 endpoint must be a valid HTTPS URL");
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    throw new ConfigError("R2_ENDPOINT_INVALID", "R2 endpoint must use http or https");
  }

  return {
    endpointUrl: parsed.origin,
    bucketName,
    accessKeyId,
    secretAccessKey,
  };
}

function createAwsClient(config: R2SignerConfig): AwsClient {
  return new AwsClient({
    accessKeyId: config.accessKeyId,
    secretAccessKey: config.secretAccessKey,
    service: "s3",
    region: "auto",
  });
}

function buildObjectUrl(config: R2SignerConfig, objectKey: string): URL {
  const encodedBucket = encodeURIComponent(config.bucketName);
  const encodedKey = encodeObjectKey(objectKey);
  return new URL(`${config.endpointUrl}/${encodedBucket}/${encodedKey}`);
}

export async function signSinglePutUrl(params: {
  env: Env;
  objectKey: string;
  contentType?: string;
  expiresInSeconds?: number;
}): Promise<{ url: string; expiresInSeconds: number }> {
  const config = resolveR2SignerConfig(params.env);
  const ttl = clampTtl(params.expiresInSeconds ?? DEFAULT_UPLOAD_TTL_SECONDS);
  const url = buildObjectUrl(config, params.objectKey);
  url.searchParams.set("X-Amz-Expires", String(ttl));

  const client = createAwsClient(config);
  const headers: Record<string, string> = {};
  if (params.contentType) {
    headers["Content-Type"] = params.contentType;
  }
  const signed = await client.sign(url.toString(), {
    method: "PUT",
    headers,
    aws: { signQuery: true },
  });
  return { url: signed.url, expiresInSeconds: ttl };
}

export async function signMultipartPartPutUrl(params: {
  env: Env;
  objectKey: string;
  uploadId: string;
  partNumber: number;
  expiresInSeconds?: number;
}): Promise<{ url: string; expiresInSeconds: number }> {
  const config = resolveR2SignerConfig(params.env);
  const ttl = clampTtl(params.expiresInSeconds ?? DEFAULT_UPLOAD_TTL_SECONDS);
  const url = buildObjectUrl(config, params.objectKey);
  url.searchParams.set("partNumber", String(params.partNumber));
  url.searchParams.set("uploadId", params.uploadId);
  url.searchParams.set("X-Amz-Expires", String(ttl));

  const client = createAwsClient(config);
  const signed = await client.sign(url.toString(), {
    method: "PUT",
    aws: { signQuery: true },
  });
  return { url: signed.url, expiresInSeconds: ttl };
}

export async function signGetDownloadUrl(params: {
  env: Env;
  objectKey: string;
  fileName: string;
  contentType?: string;
  expiresInSeconds?: number;
}): Promise<{ url: string; expiresInSeconds: number }> {
  const config = resolveR2SignerConfig(params.env);
  const ttl = clampTtl(params.expiresInSeconds ?? DEFAULT_DOWNLOAD_TTL_SECONDS);
  const url = buildObjectUrl(config, params.objectKey);
  url.searchParams.set(
    "response-content-disposition",
    buildAttachmentContentDisposition(params.fileName),
  );
  if (params.contentType) {
    url.searchParams.set("response-content-type", params.contentType);
  }
  url.searchParams.set("X-Amz-Expires", String(ttl));

  const client = createAwsClient(config);
  const signed = await client.sign(url.toString(), {
    method: "GET",
    aws: { signQuery: true },
  });
  return { url: signed.url, expiresInSeconds: ttl };
}
