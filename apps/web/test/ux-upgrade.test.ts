import { describe, expect, it } from "vitest";
import {
  CriticSummarySchema,
  DatasetFingerprintSchema,
  type CleaningRule,
  type ComplianceAuditReport,
  type JobEvent,
  type JobSummary,
} from "@qanalysis/contracts";
import {
  PREVIEW_HEAD_BYTES,
  inspectLocalFilePreview,
  suggestSnakeHeader,
} from "../src/lib/browserPreview";
import { LEARNING_TOPICS, mapOpToLearnTopicId } from "../src/lib/learningCatalog";
import {
  applyPreflightPresetsToRules,
  isValidSafeColumnName,
} from "../src/lib/preflightPresets";
import {
  buildCleaningRoadmap,
  buildPlainEnglishBullets,
  buildSimpleFourStageSummary,
  cleanGateDetail,
  detectActiveLearnTopicId,
  extractAdvisorInfo,
  extractLoopRewindAlerts,
  extractUncompressedSavings,
  getRuleTargetLabel,
  humanizeGateName,
  partitionAndSortAppliedRules,
  partitionColumnOperations,
  syncComplianceSummaryGates,
} from "../src/lib/roadmapBuilder";

describe("browserPreview (bounded 256 KB head slice)", () => {
  it("parses UTF-8 BOM CSV headers, delimiter, rough types, and disguised nulls without full read", async () => {
    const csv =
      "\ufeffTransaction ID,Price Per Unit,Qty,Order Date\n" +
      "TX1,12.5,3,2026-01-01\n" +
      "TX2,N/A,2,2026-01-02\n" +
      "TX3,ERROR,5,2026-01-03\n";
    const file = new File([csv], "sales.csv", { type: "text/csv" });
    const prev = await inspectLocalFilePreview(file, "csv");
    expect(prev.hasUtf8Bom).toBe(true);
    expect(prev.delimiter).toBe(",");
    expect(prev.columnCount).toBe(4);
    expect(prev.columns[0]?.name).toBe("Transaction ID");
    expect(prev.columns[1]?.roughKind).toBe("number");
    expect(prev.columns[3]?.roughKind).toBe("date");
    expect(prev.disguisedNullHitsInSample).toBe(2);
    expect(prev.estimatedRows).toBe(3);
    expect(prev.inspectedBytes).toBeLessThanOrEqual(PREVIEW_HEAD_BYTES);
    expect(prev.computeRoute).toBe("local_t4g");
    expect(suggestSnakeHeader("Price ($)", 1)).toBe("price_usd");
  });

  it("handles binary archives and routes >= 1 GB effective size to AWS Batch Spot", async () => {
    const fakeGz = new File([new Uint8Array(10)], "big.csv.gz", {
      type: "application/gzip",
    });
    Object.defineProperty(fakeGz, "size", { value: 400 * 1024 * 1024 }); // 1.8 GB effective
    const prev = await inspectLocalFilePreview(fakeGz, "gz");
    expect(prev.isTextSampled).toBe(false);
    expect(prev.inspectedBytes).toBe(0);
    expect(prev.computeRoute).toBe("batch_spot_r7gd");
  });
});

describe("learningCatalog", () => {
  it("contains unique curated topics with verified HTTPS references", () => {
    const ids = new Set(LEARNING_TOPICS.map((t) => t.id));
    expect(ids.size).toBe(LEARNING_TOPICS.length);
    expect(LEARNING_TOPICS.length).toBeGreaterThanOrEqual(15);
    for (const topic of LEARNING_TOPICS) {
      expect(topic.title.length).toBeGreaterThan(3);
      expect(topic.formula.length).toBeGreaterThan(4);
      expect(topic.examples.length).toBeGreaterThanOrEqual(2);
      expect(topic.references.length).toBeGreaterThanOrEqual(1);
      for (const ref of topic.references) {
        expect(ref.url.startsWith("https://")).toBe(true);
      }
    }
    expect(mapOpToLearnTopicId("recover_algebraic")).toBe("algebraic_recovery");
    expect(mapOpToLearnTopicId("mask_pii")).toBe("pii_luhn_hashing");
  });
});

describe("preflightPresets", () => {
  const sampleRules: CleaningRule[] = [
    {
      id: "r1",
      op: "rename_column",
      column: "Price Per Unit",
      newName: "price_per_unit",
      category: "structural",
      severity: "low",
      enabled: true,
      rationale: "Normalize header",
      estimatedRowsAffected: 0,
    },
    {
      id: "r2",
      op: "clip_outliers_iqr",
      column: "total_spent",
      multiplier: 1.5,
      category: "outliers",
      severity: "low",
      enabled: false,
      rationale: "Optional clip",
      estimatedRowsAffected: 60,
    },
    {
      id: "r3",
      op: "scale_numeric",
      column: "price_per_unit",
      method: "minmax",
      category: "ml_prep",
      severity: "low",
      enabled: false,
      rationale: "Scale",
      estimatedRowsAffected: 100,
    },
    {
      id: "r4",
      op: "mask_pii",
      column: "email",
      piiType: "email",
      strategy: "mask_partial",
      category: "privacy",
      severity: "high",
      enabled: true,
      rationale: "Mask email",
      estimatedRowsAffected: 50,
    },
  ];

  it("applies ml_modeling, clip_iqr, strict_privacy, and safe column renames", () => {
    expect(isValidSafeColumnName("unit_price")).toBe(true);
    expect(isValidSafeColumnName("bad; DROP TABLE x")).toBe(false);

    const mlOut = applyPreflightPresetsToRules(sampleRules, {
      goal: "ml_modeling",
      outlierPolicy: "clip_iqr",
      columnRenames: { "Price Per Unit": "unit_price" },
      savedAt: "2026-12-27T00:00:00Z",
    });
    expect(mlOut.find((r) => r.id === "r1")).toMatchObject({ newName: "unit_price" });
    expect(mlOut.find((r) => r.id === "r2")?.enabled).toBe(true);
    expect(mlOut.find((r) => r.id === "r3")?.enabled).toBe(true);

    const strictOut = applyPreflightPresetsToRules(sampleRules, {
      goal: "strict_privacy",
      outlierPolicy: "flag_only",
      columnRenames: { "Price Per Unit": "x; DROP TABLE y" },
      savedAt: "2026-12-27T00:00:00Z",
    });
    expect(strictOut.find((r) => r.id === "r1")).toMatchObject({ newName: "price_per_unit" });
    expect(strictOut.find((r) => r.id === "r3")?.enabled).toBe(false);
    expect(strictOut.find((r) => r.id === "r4")).toMatchObject({ strategy: "hash_sha256_salted" });
  });
});

describe("roadmapBuilder & archive_(3).zip screenshot fixes", () => {
  const mockJob: JobSummary = {
    id: "ff1d3b7a",
    datasetName: "archive (3)",
    mode: "auto_apply",
    status: "completed",
    stageProgress: 100,
    totalFiles: 1,
    totalBytes: 226558,
    uploadedFiles: 1,
    uploadedBytes: 226558,
    qualityScoreBefore: 88.9,
    qualityScoreAfter: 99.0,
    anomaliesCaught: 65,
    piiFieldsDetected: 0,
    piiValuesMasked: 0,
    rowsInput: 12575,
    rowsOutput: 12575,
    rowsDeduplicated: 0,
    outputParquetBytes: 144944,
    plannerMode: "deterministic_fallback",
    llmPromptTokens: 0,
    llmCompletionTokens: 0,
    inputManifestSha256: "a".repeat(64),
    recipeSha256: "b".repeat(64),
    outputSha256: "c".repeat(64),
    errorCode: null,
    errorMessage: null,
    expiresAt: "2026-12-28T00:00:00Z",
    createdAt: "2026-12-27T11:30:00Z",
    updatedAt: "2026-12-27T11:31:00Z",
  };

  const mockEvents: JobEvent[] = [
    {
      id: 1,
      jobId: "ff1d3b7a",
      stage: "profiling",
      level: "info",
      message: "Verified ZIP 'archive (3).zip': 1 tabular file(s), 1.1 MiB uncompressed.",
      createdAt: "2026-12-27T11:30:01Z",
    },
    {
      id: 2,
      jobId: "ff1d3b7a",
      stage: "cleaning",
      level: "info",
      message: "Applied rule 19/22: recover_algebraic on total_spent",
      createdAt: "2026-12-27T11:30:04Z",
    },
  ];

  it("extracts uncompressed savings, syncs 8/8 -> 9/9, formats targets, and builds 8 nodes", () => {
    const info = extractUncompressedSavings(mockEvents, 144944, 226558);
    expect(info).not.toBeNull();
    expect(info!.ratioVsRaw).toBeGreaterThan(7.5);

    expect(
      syncComplianceSummaryGates("Verification gates passed: 8/8. Done.", 9, 9),
    ).toBe("Verification gates passed: 9/9. Done.");

    expect(
      detectActiveLearnTopicId({ ...mockJob, status: "cleaning" }, mockEvents),
    ).toBe("algebraic_recovery");

    expect(
      getRuleTargetLabel({
        id: "alg1",
        op: "recover_algebraic",
        relation: "multiply",
        colA: "price_per_unit",
        colB: "quantity",
        colC: "total_spent",
        minMatchRate: 0.98,
        category: "hygiene",
        severity: "medium",
        enabled: true,
        rationale: "Exact row math",
        estimatedRowsAffected: 609,
      }),
    ).toBe("price_per_unit × quantity = total_spent");

    const nodes = buildCleaningRoadmap({
      job: mockJob,
      events: mockEvents,
      fingerprint: null,
      rules: null,
      audit: null,
    });
    expect(nodes).toHaveLength(8);
    expect(nodes.every((n) => n.state === "done")).toBe(true);
  });

  it("de-emphasizes 0-row recover_functional_dep and builds plain-English bullets", () => {
    const part = partitionColumnOperations(
      {
        column: "price_per_unit",
        typeBefore: "VARCHAR",
        typeAfter: "DOUBLE",
        nullsBefore: 609,
        nullsAfter: 0,
        disguisedNullsBefore: 0,
        disguisedNullsAfter: 0,
        outliersBefore: 0,
        outliersAfter: 0,
        operations: ["rename_column", "cast_type", "recover_functional_dep", "recover_algebraic"],
      },
      [
        {
          ruleId: "fd1",
          op: "recover_functional_dep",
          column: "price_per_unit",
          category: "hygiene",
          rationale: "lookup",
          applied: true,
          skippedReason: null,
          rowsAffected: 0,
        },
        {
          ruleId: "alg1",
          op: "recover_algebraic",
          column: "total_spent",
          category: "hygiene",
          rationale: "Deterministically recover missing operands via 'price_per_unit * quantity == total_spent' before statistical imputation.",
          applied: true,
          skippedReason: null,
          rowsAffected: 609,
        },
      ],
    );
    expect(part.noopOps).toEqual(["recover_functional_dep"]);
    expect(part.activeOps).toContain("recover_algebraic");

    const bullets = buildPlainEnglishBullets(
      {
        schemaVersion: "1.0",
        jobId: "ff1d3b7a",
        datasetName: "archive (3)",
        generatedAt: "2026-12-27T11:31:00Z",
        expiresAt: "2026-12-28T11:31:00Z",
        lineage: {
          algorithm: "SHA-256",
          inputManifestSha256: "a".repeat(64),
          recipeSha256: "b".repeat(64),
          outputSha256: "c".repeat(64),
          lineageChainSha256: "d".repeat(64),
        },
        execution: {
          engineVersion: "0.2.0",
          duckdbVersion: "1.5.6",
          memoryLimit: "450MB",
          outOfCoreSpillUsed: true,
          durationMs: 6300,
          plannerSource: "deterministic_fallback",
          llmModel: null,
          llmPromptTokens: 0,
          llmCompletionTokens: 0,
          rawRowsSentToLlm: 0,
        },
        metrics: {
          filesInput: 1,
          bytesInput: 226558,
          bytesOutputParquet: 144944,
          compressionRatio: 1.56,
          rowsInput: 12575,
          rowsOutput: 12575,
          rowsDeduplicated: 0,
          anomaliesCaught: 65,
          piiFieldsDetected: 0,
          piiValuesMasked: 0,
          qualityScoreBefore: 88.9,
          qualityScoreAfter: 99.0,
          qualityDelta: 10.1,
        },
        qualityGates: [],
        appliedRules: [
          {
            ruleId: "alg1",
            op: "recover_algebraic",
            column: "total_spent",
            category: "hygiene",
            rationale: "Deterministically recover missing operands via 'price_per_unit * quantity == total_spent' before statistical imputation.",
            applied: true,
            skippedReason: null,
            rowsAffected: 609,
          },
        ],
        approvedRules: [],
        outputFiles: [],
        columnDiffs: [],
        complianceSummary: "Verification gates passed: 8/8.",
        storagePolicy: {
          storageClass: "Standard",
          autoDeleteHours: 24,
          egressCostUsd: 0,
        },
      } as ComplianceAuditReport,
      extractUncompressedSavings(mockEvents, 144944, 226558),
    );
    expect(bullets.some((b) => b.category === "Exact math" && b.metricBadge === "609 recovered")).toBe(true);
  });

  it("never shows premature Clean/Verified/Typed/Checked on pending profiling nodes and humanizes gates/rules", () => {
    const profilingJob: JobSummary = {
      ...mockJob,
      status: "profiling",
      stageProgress: 22,
      qualityScoreBefore: null,
      qualityScoreAfter: null,
    };
    const nodes = buildCleaningRoadmap({
      job: profilingJob,
      events: [],
      fingerprint: null,
      rules: null,
      audit: null,
    });
    for (const id of ["structure", "hygiene", "types", "math_recovery", "verify_ready"]) {
      const node = nodes.find((n) => n.id === id)!;
      expect(node.state).toBe("pending");
      expect(node.headlineMetric).toBeNull();
    }

    const four = buildSimpleFourStageSummary(profilingJob);
    expect(four.stages).toHaveLength(4);
    expect(four.stages.map((s) => s.state)).toEqual(["done", "active", "pending", "pending"]);

    const reviewFour = buildSimpleFourStageSummary({ ...profilingJob, status: "awaiting_review" });
    expect(reviewFour.stages[2]!.state).toBe("paused");

    const doneFour = buildSimpleFourStageSummary(mockJob);
    expect(doneFour.stages.every((s) => s.state === "done")).toBe(true);

    const expiredCompletedFour = buildSimpleFourStageSummary({ ...mockJob, status: "expired" });
    expect(expiredCompletedFour.stages.every((s) => s.state === "done")).toBe(true);
    const expiredNodes = buildCleaningRoadmap({
      job: { ...mockJob, status: "expired" },
      events: [],
      fingerprint: null,
      rules: null,
      audit: null,
    });
    expect(expiredNodes.every((n) => n.state === "done")).toBe(true);

    expect(humanizeGateName("no_unexpected_empty_columns")).toBe("No columns accidentally emptied");
    expect(
      cleanGateDetail(
        "Unresolved missing values preserved (dates=none; other=['amount=7402', 'asin=1'])",
      ),
    ).not.toContain("['amount=7402'");

    const sorted = partitionAndSortAppliedRules([
      {
        ruleId: "s1",
        op: "clip_outliers_iqr",
        column: "a",
        category: "outliers",
        rationale: "skip",
        applied: false,
        skippedReason: "Disabled",
        rowsAffected: 0,
      },
      {
        ruleId: "a0",
        op: "trim_whitespace",
        column: "b",
        category: "hygiene",
        rationale: "trim",
        applied: true,
        skippedReason: null,
        rowsAffected: 0,
      },
      {
        ruleId: "a1",
        op: "drop_exact_duplicates",
        column: null,
        category: "deduplication",
        rationale: "dedup",
        applied: true,
        skippedReason: null,
        rowsAffected: 1347,
      },
    ]);
    expect(sorted.applied.map((r) => r.ruleId)).toEqual(["a1", "a0"]);
    expect(sorted.skipped.map((r) => r.ruleId)).toEqual(["s1"]);
  });

  it("handles 240-char truncated unresolved null strings, advisor/loop events, and stage rewind flags cleanly", () => {
    const truncated =
      "Unresolved missing values preserved as NULL and documented (dates=none; other=['order_delivered=2965', 'order_approved=160', 'col_cut=12";
    const cleaned = cleanGateDetail(truncated);
    expect(cleaned).not.toContain("other=['");
    expect(cleaned).toContain("order_delivered (2,965)");
    expect(cleaned).toContain("order_approved (160)");
    expect(cleaned).not.toContain("col_cut");

    const parsedCritic = CriticSummarySchema.parse({
      status: "revised",
      provider: "gemini",
      model: "gemini-3.1-flash-lite",
      iterations: 2,
      issuesFound: ["Collapsed repeated events"],
      appliedPatches: ["Disabled deduplicate_by_keys on user_information"],
      rejectedPatches: [],
      documentOnly: [],
      notes: "Rewound to Dedup & Privacy and verified output.",
      rawRowsSentToLlm: 0,
      advisorStatus: "applied",
      advisorNote: "Verified multi-table schema.",
      advisorSuggestions: [
        {
          stageId: "headers_drop",
          action: "disable",
          op: "drop_column",
          column: "order_status",
          applied: true,
          rationale: "Preserve disjoint cross-table column.",
        },
      ],
      stageRewinds: [
        {
          iteration: 1,
          targetStage: "dedup_privacy",
          stageLabel: "Dedup & Privacy",
          mistake: "Collapsed repeated events",
          columns: ["user_information"],
          patchCount: 1,
          outcome: "applied_and_rerun",
        },
      ],
    });
    expect(parsedCritic.stageRewinds?.[0]?.targetStage).toBe("dedup_privacy");

    const fpCompat = DatasetFingerprintSchema.shape.schemaCompatibility.parse("disjoint_tables");
    expect(fpCompat).toBe("disjoint_tables");

    const events: JobEvent[] = [
      {
        id: 10,
        jobId: "j1",
        stage: "advisor",
        level: "metric",
        message: "Advisor reviewed recipe.",
        metrics: {
          advisorStatus: "applied",
          advisorNote: "Checked multi-table plan.",
          advisorSuggestionsJson: JSON.stringify(parsedCritic.advisorSuggestions),
        },
        createdAt: "2026-12-30T10:00:00Z",
      },
      {
        id: 11,
        jobId: "j1",
        stage: "loop",
        level: "warning",
        message: "Critic flagged [Dedup & Privacy]: Collapsed repeated events",
        createdAt: "2026-12-30T10:00:05Z",
      },
    ];
    const advInfo = extractAdvisorInfo(events);
    expect(advInfo.status).toBe("applied");
    expect(advInfo.suggestions).toHaveLength(1);
    expect(extractLoopRewindAlerts(events)).toHaveLength(1);

    const nodes = buildCleaningRoadmap({
      fingerprint: null,
      rules: null,
      job: {
        id: "j1",
        datasetName: "events",
        mode: "review_rules",
        status: "completed",
        stageProgress: 100,
        totalFiles: 1,
        totalBytes: 1024,
        uploadedFiles: 1,
        uploadedBytes: 1024,
        qualityScoreBefore: 70,
        qualityScoreAfter: 95,
        anomaliesCaught: 2,
        piiFieldsDetected: 0,
        piiValuesMasked: 0,
        rowsInput: 10,
        rowsOutput: 10,
        rowsDeduplicated: 0,
        outputParquetBytes: 512,
        plannerMode: "llm_gemini",
        llmPromptTokens: 0,
        llmCompletionTokens: 0,
        inputManifestSha256: null,
        recipeSha256: null,
        outputSha256: null,
        errorCode: null,
        errorMessage: null,
        expiresAt: "2026-12-31T00:00:00Z",
        createdAt: "2026-12-30T10:00:00Z",
        updatedAt: "2026-12-30T10:01:00Z",
      },
      events,
      audit: {
        schemaVersion: "1.0",
        jobId: "j1",
        datasetName: "events",
        generatedAt: "2026-12-30T10:01:00Z",
        expiresAt: "2026-12-31T00:00:00Z",
        lineage: {
          algorithm: "SHA-256",
          inputManifestSha256: "a".repeat(64),
          recipeSha256: "b".repeat(64),
          outputSha256: "c".repeat(64),
          lineageChainSha256: "d".repeat(64),
        },
        execution: {
          engineVersion: "0.2.0",
          duckdbVersion: "1.5.6",
          memoryLimit: "450MB",
          outOfCoreSpillUsed: false,
          durationMs: 1200,
          plannerSource: "llm_gemini",
          llmModel: "gemini-3.1-flash-lite",
          llmPromptTokens: 0,
          llmCompletionTokens: 0,
          rawRowsSentToLlm: 0,
        },
        metrics: {
          filesInput: 1,
          bytesInput: 1024,
          bytesOutputParquet: 512,
          compressionRatio: 2,
          rowsInput: 10,
          rowsOutput: 10,
          rowsDeduplicated: 0,
          anomaliesCaught: 2,
          piiFieldsDetected: 0,
          piiValuesMasked: 0,
          qualityScoreBefore: 70,
          qualityScoreAfter: 95,
          qualityDelta: 25,
        },
        qualityGates: [],
        appliedRules: [],
        approvedRules: [],
        outputFiles: [],
        csvFile: null,
        bundleFile: null,
        columnDiffs: [],
        complianceSummary: "Verification gates passed: 0/0. Zero raw rows exposed.",
        criticSummary: parsedCritic,
        storagePolicy: {
          storageClass: "Standard",
          autoDeleteHours: 24,
          egressCostUsd: 0,
        },
      },
    });
    const finalNode = nodes.find((n) => n.id === "verify_ready");
    expect(finalNode?.revised).toBe(true);
  });
});
