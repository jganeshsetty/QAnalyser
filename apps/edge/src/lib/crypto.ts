const textEncoder = new TextEncoder();

export const HMAC_MAX_REPLAY_WINDOW_SECONDS = 300;

function toArrayBufferView(input: string | Uint8Array | ArrayBuffer): ArrayBuffer {
  if (typeof input === "string") {
    const bytes = textEncoder.encode(input);
    const copy = new Uint8Array(bytes.byteLength);
    copy.set(bytes);
    return copy.buffer;
  }
  if (input instanceof ArrayBuffer) {
    return input;
  }
  const copy = new Uint8Array(input.byteLength);
  copy.set(input);
  return copy.buffer;
}

function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 1) {
    const byte = bytes[i] ?? 0;
    out += byte.toString(16).padStart(2, "0");
  }
  return out;
}

export async function sha256Digest(input: string | Uint8Array | ArrayBuffer): Promise<ArrayBuffer> {
  return crypto.subtle.digest("SHA-256", toArrayBufferView(input));
}

export async function sha256Hex(input: string | Uint8Array | ArrayBuffer): Promise<string> {
  const digest = await sha256Digest(input);
  return bytesToHex(new Uint8Array(digest));
}

/**
 * Constant-time string comparison via SHA-256 digesting both sides first so
 * length differences cannot leak via early return timing.
 */
export async function timingSafeEqualStrings(provided: string, expected: string): Promise<boolean> {
  const [providedHash, expectedHash] = await Promise.all([
    sha256Digest(provided),
    sha256Digest(expected),
  ]);
  return crypto.subtle.timingSafeEqual(providedHash, expectedHash);
}

/**
 * Generates a cryptographically secure random hex token (default 32 bytes = 256 bits).
 */
export function generateJobToken(byteLength = 32): string {
  const bytes = new Uint8Array(byteLength);
  crypto.getRandomValues(bytes);
  return bytesToHex(bytes);
}

function canonicalizeValue(value: unknown, seen: WeakSet<object>): unknown {
  if (value === null || value === undefined) {
    return value;
  }
  const valueType = typeof value;
  if (valueType === "boolean" || valueType === "string") {
    return value;
  }
  if (valueType === "number") {
    if (!Number.isFinite(value)) {
      throw new Error("Non-finite numbers are not allowed in canonical JSON");
    }
    return value;
  }
  if (valueType === "bigint") {
    throw new Error("BigInt values are not allowed in canonical JSON");
  }
  if (valueType !== "object") {
    return undefined;
  }

  const obj = value as object;
  if (seen.has(obj)) {
    throw new Error("Circular references are not allowed in canonical JSON");
  }
  seen.add(obj);

  try {
    if (Array.isArray(obj)) {
      return obj.map((item) => {
        const normalized = canonicalizeValue(item, seen);
        return normalized === undefined ? null : normalized;
      });
    }

    const record = obj as Record<string, unknown>;
    const sortedKeys = Object.keys(record).sort();
    const out: Record<string, unknown> = {};
    for (const key of sortedKeys) {
      const normalized = canonicalizeValue(record[key], seen);
      if (normalized !== undefined) {
        out[key] = normalized;
      }
    }
    return out;
  } finally {
    seen.delete(obj);
  }
}

/**
 * Deterministic JSON serialization with recursively sorted object keys
 * for cryptographic SHA-256 lineage hashing.
 */
export function canonicalJsonStringify(value: unknown): string {
  const canonical = canonicalizeValue(value, new WeakSet<object>());
  const serialized = JSON.stringify(canonical);
  if (serialized === undefined) {
    throw new Error("Unable to serialize canonical JSON value");
  }
  return serialized;
}

export async function computeHmacSha256Hex(
  secret: string,
  timestampSeconds: string,
  rawBody: string | Uint8Array,
): Promise<string> {
  if (!secret) {
    throw new Error("HMAC secret must not be empty");
  }
  const key = await crypto.subtle.importKey(
    "raw",
    toArrayBufferView(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const bodyText =
    typeof rawBody === "string" ? rawBody : new TextDecoder().decode(rawBody);
  const signingInput = `${timestampSeconds}.${bodyText}`;
  const signature = await crypto.subtle.sign("HMAC", key, toArrayBufferView(signingInput));
  return bytesToHex(new Uint8Array(signature));
}

export interface HmacVerificationResult {
  valid: boolean;
  reason?: string;
}

export async function verifyHmacSignature(params: {
  secret: string;
  timestampHeader: string | null;
  signatureHeader: string | null;
  rawBody: string;
  nowSeconds?: number;
  maxReplaySeconds?: number;
}): Promise<HmacVerificationResult> {
  const {
    secret,
    timestampHeader,
    signatureHeader,
    rawBody,
    nowSeconds = Math.floor(Date.now() / 1000),
    maxReplaySeconds = HMAC_MAX_REPLAY_WINDOW_SECONDS,
  } = params;

  if (!secret) {
    return { valid: false, reason: "missing_server_secret" };
  }
  if (!timestampHeader || !signatureHeader) {
    return { valid: false, reason: "missing_signature_headers" };
  }
  if (!/^\d{10,12}$/.test(timestampHeader.trim())) {
    return { valid: false, reason: "invalid_timestamp_format" };
  }

  const tsSeconds = Number.parseInt(timestampHeader.trim(), 10);
  if (!Number.isSafeInteger(tsSeconds)) {
    return { valid: false, reason: "invalid_timestamp" };
  }
  if (Math.abs(nowSeconds - tsSeconds) > maxReplaySeconds) {
    return { valid: false, reason: "timestamp_outside_replay_window" };
  }

  const normalizedProvided = signatureHeader
    .trim()
    .toLowerCase()
    .replace(/^sha256=/, "");
  if (!/^[a-f0-9]{64}$/.test(normalizedProvided)) {
    return { valid: false, reason: "invalid_signature_format" };
  }

  const expectedHex = await computeHmacSha256Hex(
    secret,
    timestampHeader.trim(),
    rawBody,
  );
  const matches = await timingSafeEqualStrings(normalizedProvided, expectedHex);
  return matches ? { valid: true } : { valid: false, reason: "signature_mismatch" };
}

export async function verifyBearerTokenConstantTime(
  authorizationHeader: string | null,
  expectedTokenHashHex: string,
  fallbackTokenHeader?: string | null,
): Promise<boolean> {
  let token: string | null = null;
  if (authorizationHeader) {
    const match = /^Bearer\s+(\S+)$/i.exec(authorizationHeader.trim());
    if (match?.[1]) {
      token = match[1];
    }
  }
  if (!token && fallbackTokenHeader) {
    const trimmed = fallbackTokenHeader.trim();
    if (trimmed.length > 0) {
      token = trimmed;
    }
  }
  if (!token || !/^[a-f0-9]{64}$/i.test(expectedTokenHashHex)) {
    return false;
  }
  const providedHash = await sha256Hex(token);
  return timingSafeEqualStrings(providedHash, expectedTokenHashHex.toLowerCase());
}
