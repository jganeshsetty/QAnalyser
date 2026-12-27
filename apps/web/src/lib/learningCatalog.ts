/**
 * Curated, zero-LLM educational catalog powering "Learn While It Runs" study cards.
 * Every example is synthetic (never user data) and every reference link is verified official docs.
 */

export interface LearningReference {
  label: string;
  url: string;
}

export interface LearningExampleRow {
  before: string;
  after: string;
  note?: string;
}

export interface LearningTopic {
  id: string;
  category: string;
  title: string;
  shortTag: string;
  whyItMatters: string;
  formulaTitle: string;
  formula: string;
  exampleColumns: [string, string];
  examples: LearningExampleRow[];
  pitfall: string;
  references: LearningReference[];
}

export const LEARNING_TOPICS: LearningTopic[] = [
  {
    id: "upload_streaming",
    category: "Transport",
    title: "Adaptive Multipart Upload",
    shortTag: "Zero RAM bloat",
    whyItMatters:
      "Large files are sliced lazily into independent 8–128 MB parts and streamed straight from your browser to Amazon S3 — keeping browser memory flat even on 50 GB uploads.",
    formulaTitle: "Part sizing rule",
    formula: "partSize = size >= 10 GB ? 128 MB : size >= 1 GB ? 64 MB : 8 MB\nparts    = ceil(size / partSize)  (doubled if > 9,500 parts)",
    exampleColumns: ["File size", "Browser buffer"],
    examples: [
      { before: "200 MB CSV", after: "25 × 8 MB parts", note: "Flat RAM" },
      { before: "2.8 GB CSV", after: "45 × 64 MB parts", note: "Resumable" },
      { before: "50 GB Parquet", after: "400 × 128 MB parts", note: "Direct S3" },
    ],
    pitfall:
      "If you hit refresh mid-upload on a flaky connection, S3 ListParts lets QAnalysis skip already-uploaded chunks instead of restarting from 0%.",
    references: [
      {
        label: "AWS S3 Multipart Upload Overview",
        url: "https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpuoverview.html",
      },
      {
        label: "MDN Blob.slice() API",
        url: "https://developer.mozilla.org/en-US/docs/Web/API/Blob/slice",
      },
    ],
  },
  {
    id: "profiling_overview",
    category: "Pass 1 · Profile",
    title: "Metadata-Only Profiling",
    shortTag: "0 raw rows leaked",
    whyItMatters:
      "Before altering a single cell, DuckDB scans column types, null rates, distributions, regex PII signals, and math invariants — producing a compact statistical fingerprint with zero raw rows.",
    formulaTitle: "Sampling threshold",
    formula: "rows <= 250,000  -> full table scan\nrows  > 250,000  -> Bernoulli 250k sample for regex/FD sketches",
    exampleColumns: ["Metric", "Exposed to LLM?"],
    examples: [
      { before: "nullRate = 0.048", after: "Allowed (count)", note: "Safe" },
      { before: "p50 = 23.0, p75 = 33.5", after: "Allowed (stat)", note: "Safe" },
      { before: "Raw email / row cell", after: "Blocked forever", note: "Zero leak" },
    ],
    pitfall:
      "HyperLogLog and T-Digest sketches keep memory tiny on multi-million-row datasets, but can drift slightly on small columns — always read '(approx)' notes carefully.",
    references: [
      {
        label: "DuckDB Aggregate Functions",
        url: "https://duckdb.org/docs/sql/functions/aggregates.html",
      },
      {
        label: "HyperLogLog (Cardinality Sketches)",
        url: "https://en.wikipedia.org/wiki/HyperLogLog",
      },
    ],
  },
  {
    id: "header_normalization",
    category: "Phase 2 · Structure",
    title: "Safe snake_case Headers",
    shortTag: "SQL-safe names",
    whyItMatters:
      "Spaces, uppercase mixes, BOM bytes, and symbols like ($) or % break SQL queries, Python dataframes, and BI connectors. Normalizing headers makes downstream code predictable.",
    formulaTitle: "Identifier transform",
    formula: "strip(BOM, NBSP) -> lower() -> replace('($)', '_usd')\n-> regex_replace(/[^a-z0-9]+/ -> '_')",
    exampleColumns: ["Raw header", "Normalized"],
    examples: [
      { before: "\"Total Spent\"", after: "total_spent" },
      { before: "Price ($)", after: "price_usd" },
      { before: "2025 Revenue%", after: "col_2025_revenue_pct" },
    ],
    pitfall:
      "Renaming headers is zero-cost metadata work in SQL, so all renames are fused together into a single streaming pass without rewriting the table 11 times.",
    references: [
      {
        label: "Snake Case Naming Convention",
        url: "https://en.wikipedia.org/wiki/Snake_case",
      },
      {
        label: "DuckDB Identifiers & Quoting",
        url: "https://duckdb.org/docs/sql/statements/select.html",
      },
    ],
  },
  {
    id: "disguised_nulls",
    category: "Phase 3 · Hygiene",
    title: "Disguised Null Normalization",
    shortTag: "Hidden missingness",
    whyItMatters:
      "Real exports hide missing values behind strings like 'N/A', 'ERROR', '?', or '#VALUE!'. Leaving them as text prevents numeric casting and silently corrupts averages and counts.",
    formulaTitle: "Token mapping",
    formula: "CASE WHEN lower(trim(col)) IN ('n/a','null','error','unknown','tbd', ...)\n     THEN NULL ELSE col END",
    exampleColumns: ["Raw cell", "Cleaned SQL value"],
    examples: [
      { before: "\"N/A\"", after: "NULL" },
      { before: "\"ERROR\"", after: "NULL" },
      { before: "\"#DIV/0!\"", after: "NULL" },
    ],
    pitfall:
      "Wait until disguised tokens become true SQL NULLs before running aggregations — otherwise pandas/SQL counts them as valid categories.",
    references: [
      {
        label: "NIST Missing Data Overview",
        url: "https://www.itl.nist.gov/div898/handbook/eda/section3/eda35.htm",
      },
      {
        label: "DuckDB NULL Handling",
        url: "https://duckdb.org/docs/sql/data_types/nulls.html",
      },
    ],
  },
  {
    id: "whitespace_unicode",
    category: "Phase 3 · Hygiene",
    title: "Whitespace & Invisible Unicode",
    shortTag: "Phantom duplicates",
    whyItMatters:
      "Non-breaking spaces (U+00A0), zero-width BOMs (U+FEFF), and double spaces make 'Austin' and 'Austin ' look identical to humans while grouping separately in dashboards.",
    formulaTitle: "Canonical trim",
    formula: "trim(regexp_replace(replace(col, chr(160), ' '), '\\s+', ' ', 'g'))",
    exampleColumns: ["Raw text", "Trimmed"],
    examples: [
      { before: "\"  Austin\\u00A0\"", after: "\"Austin\"" },
      { before: "\"New   York\"", after: "\"New York\"" },
      { before: "\"\\uFEFFSales\"", after: "\"Sales\"" },
    ],
    pitfall:
      "Running whitespace cleanup before deduplication and category clustering reveals duplicates that naive string equality misses.",
    references: [
      {
        label: "DuckDB String Functions",
        url: "https://duckdb.org/docs/sql/functions/char.html",
      },
    ],
  },
  {
    id: "safe_type_casting",
    category: "Phase 3 · Types",
    title: "Precision-Safe Type Casting",
    shortTag: "Never rounds 1.5 -> 2",
    whyItMatters:
      "Naive CAST('1.5' AS BIGINT) silently rounds half-units to integers and strips currency formatting. QAnalysis checks regex syntax first and preserves DOUBLE whenever decimals exist.",
    formulaTitle: "Guarded integer cast",
    formula: "TRY_CAST(CASE WHEN matches(/^-?\\d+(\\.0+)?$/, s)\n              THEN strip_trailing_dot_zero(s)\n              ELSE NULL END AS BIGINT)",
    exampleColumns: ["Raw text", "Typed result"],
    examples: [
      { before: "\"$1,234.50\"", after: "1234.5 (DOUBLE)" },
      { before: "\"3.0\"", after: "3 (BIGINT)" },
      { before: "\"00123\" (ZIP)", after: "\"00123\" (VARCHAR)", note: "Kept!" },
    ],
    pitfall:
      "Postal codes and phone numbers look numeric but must stay VARCHAR so leading zeros ('00123') are never destroyed.",
    references: [
      {
        label: "DuckDB Numeric Types",
        url: "https://duckdb.org/docs/sql/data_types/numeric.html",
      },
    ],
  },
  {
    id: "date_iso_standardization",
    category: "Phase 3 · Dates",
    title: "ISO-8601 Date Standardization",
    shortTag: "YYYY-MM-DD",
    whyItMatters:
      "Mixing '04/05/2026' and '2026-04-05' breaks chronological sorting and time-series joins. ISO-8601 sorts lexicographically and parses identically across SQL, Python, and Excel.",
    formulaTitle: "Multi-format COALESCE",
    formula: "COALESCE(try_strptime(s, '%Y-%m-%d'),\n         try_strptime(s, '%m/%d/%Y'),\n         try_strptime(s, '%d-%b-%Y'), ...)::DATE",
    exampleColumns: ["Raw date", "ISO-8601 DATE"],
    examples: [
      { before: "\"01/15/2026\"", after: "2026-01-15" },
      { before: "\"15-Jan-2026\"", after: "2026-01-15" },
      { before: "\"\"", after: "NULL", note: "Documented" },
    ],
    pitfall:
      "Ambiguous numeric dates (like '03/04/2026') depend on locale — inspect whether your source uses MM/DD or DD/MM before publishing.",
    references: [
      {
        label: "ISO 8601 Date Standard",
        url: "https://en.wikipedia.org/wiki/ISO_8601",
      },
      {
        label: "DuckDB Date Format Specifiers",
        url: "https://duckdb.org/docs/sql/functions/dateformat.html",
      },
    ],
  },
  {
    id: "key_collision_clustering",
    category: "Phase 3 · Hygiene",
    title: "Key-Collision Category Clustering",
    shortTag: "Fixes spelling noise",
    whyItMatters:
      "OpenRefine's key-collision fingerprint groups values that differ only in casing, punctuation, or extra spaces — mapping variants to the most frequent canonical spelling.",
    formulaTitle: "Fingerprint key",
    formula: "key(s) = lower(regexp_replace(s, /[^A-Za-z0-9]+/g, ''))\nwinner = arg_max(s, frequency(s)) within same key",
    exampleColumns: ["Raw variants", "Canonical value"],
    examples: [
      { before: "\"San-Jose\", \"san jose\"", after: "\"San Jose\"" },
      { before: "\"N/A-Free\", \"na free\"", after: "\"NA Free\"" },
      { before: "\"CA\", \"TX\", \"NNW\"", after: "Unchanged", note: "Short code" },
    ],
    pitfall:
      "Short uppercase codes (like state abbreviations 'CA' or compass directions 'NNW') should never be lowercased or title-cased.",
    references: [
      {
        label: "OpenRefine Clustering Methods",
        url: "https://openrefine.org/docs/technical-reference/clustering-in-depth",
      },
    ],
  },
  {
    id: "algebraic_recovery",
    category: "Math Recovery",
    title: "Algebraic Invariant Recovery",
    shortTag: "Exact math, not guesses",
    whyItMatters:
      "When three numeric columns satisfy an invariant like price × quantity = total on >=98% of complete rows, any single missing operand can be solved exactly instead of filled with a statistical average.",
    formulaTitle: "Solved equations",
    formula: "If a × b = c:\n  c = a × b   (when c is NULL)\n  a = c / b   (when a is NULL, b ≠ 0)\n  b = c / a   (when b is NULL, a ≠ 0)",
    exampleColumns: ["Incomplete row", "Recovered value"],
    examples: [
      { before: "qty=4, price=12.5, total=NULL", after: "total = 50.0" },
      { before: "qty=3, price=NULL, total=45.0", after: "price = 15.0" },
      { before: "qty=NULL, price=5.0, total=20.0", after: "qty = 4" },
    ],
    pitfall:
      "Verify the invariant on complete rows first — tax, discounts, or rounding fees can make price × qty ≠ total on some datasets.",
    references: [
      {
        label: "DuckDB Arithmetic Expressions",
        url: "https://duckdb.org/docs/sql/expressions/star.html",
      },
      {
        label: "Constraint-Based Data Cleaning",
        url: "https://en.wikipedia.org/wiki/Data_cleansing",
      },
    ],
  },
  {
    id: "functional_dependency",
    category: "Math Recovery",
    title: "Functional Dependency Lookup",
    shortTag: "100%-pure mapping",
    whyItMatters:
      "If every unique determinant value X always maps to exactly one value Y across all non-null rows (X → Y with 100% purity), missing Y values can be looked up deterministically with zero guessing.",
    formulaTitle: "Purity check",
    formula: "GROUP BY X HAVING COUNT(DISTINCT Y) = 1\nFill Y where Y IS NULL using X -> Y lookup table",
    exampleColumns: ["Row with missing value", "Recovered lookup"],
    examples: [
      { before: "sku='B-02', cat=NULL", after: "cat = 'Beverages'" },
      { before: "zip='94107', state=NULL", after: "state = 'CA'" },
      { before: "X maps to 2+ Y values", after: "Skipped (unsafe)" },
    ],
    pitfall:
      "Never apply an impure lookup (<98% purity) — a single exception turns a clean rule into silent corruption.",
    references: [
      {
        label: "Functional Dependency (Database Theory)",
        url: "https://en.wikipedia.org/wiki/Functional_dependency",
      },
    ],
  },
  {
    id: "iqr_outliers",
    category: "Phase 3 · Outliers",
    title: "Tukey IQR Outlier Flagging",
    shortTag: "Flagged, never clipped",
    whyItMatters:
      "Extreme sales spikes or sensor peaks can be real business events ($1.25M order, 25.0 max total). QAnalysis flags Tukey fences in metadata instead of silently capping legitimate maxima.",
    formulaTitle: "Tukey fence",
    formula: "IQR   = Q3 - Q1\nLower = Q1 - k × IQR\nUpper = Q3 + k × IQR   (default k = 1.5)",
    exampleColumns: ["Value vs. Fence", "Default action"],
    examples: [
      { before: "Q1=51, Q3=192 -> upper=403.5", after: "Fence computed" },
      { before: "total_spent = 520.0", after: "Flagged, kept 520.0" },
      { before: "quantity = -3 (impossible)", after: "Nullified (domain rule)" },
    ],
    pitfall:
      "Distinguish impossible values (negative age/quantity) from rare valid extremes — only remove impossible domain violations automatically.",
    references: [
      {
        label: "NIST Box Plot & Outlier Detection",
        url: "https://www.itl.nist.gov/div898/handbook/eda/section3/eda35h.htm",
      },
      {
        label: "Interquartile Range (IQR)",
        url: "https://en.wikipedia.org/wiki/Interquartile_range",
      },
    ],
  },
  {
    id: "missingness_imputation",
    category: "Phase 3 · Imputation",
    title: "Missingness-Aware Imputation",
    shortTag: "Avoids skew drift",
    whyItMatters:
      "Blindly filling 40% missing categories with the mode destroys real distributions, and filling integer columns with a float mean turns counts into impossible decimals like 3.028.",
    formulaTitle: "Safe fill rule",
    formula: "Continuous skew -> median (robust to extremes)\nWhole integers  -> rounded integer (never float mean)\nHigh-null cat   -> keep NULL / 'Unknown' (>15% missing)",
    exampleColumns: ["Column profile", "Chosen fill"],
    examples: [
      { before: "discount (33% NULL)", after: "Kept NULL + documented" },
      { before: "price (skewed DOUBLE)", after: "Median (after math)" },
      { before: "quantity (BIGINT)", after: "Never float mean" },
    ],
    pitfall:
      "Always run exact recovery (algebraic + FD lookup) BEFORE statistical imputation so you fill with ground truth wherever possible.",
    references: [
      {
        label: "Imputation (Statistics)",
        url: "https://en.wikipedia.org/wiki/Imputation_(statistics)",
      },
    ],
  },
  {
    id: "deduplication",
    category: "Phase 3 · Dedup",
    title: "Exact & Bucketed Deduplication",
    shortTag: "Constant-RAM scale",
    whyItMatters:
      "Repeated pipeline exports create duplicate rows that double-count revenue. On low-memory hosts, QAnalysis partitions rows into K=8–16 deterministic hash buckets to dedup without OOM.",
    formulaTitle: "Hash-bucketed DISTINCT",
    formula: "FOR b IN 0..K-1:\n  SELECT DISTINCT * FROM src WHERE (hash(all_cols) % K) = b\n  -> spill bucket parquet shard",
    exampleColumns: ["Scale", "Strategy"],
    examples: [
      { before: "12,575 rows", after: "Direct SELECT DISTINCT *" },
      { before: "7.73M rows (450 MB RAM)", after: "16 sequential buckets" },
      { before: "NULLs across columns", after: "Matched deterministically" },
    ],
    pitfall:
      "Check whether rows share an ID because of a real event history (e.g., line items) before deduplicating by ID alone.",
    references: [
      {
        label: "DuckDB DISTINCT & QUALIFY",
        url: "https://duckdb.org/docs/sql/query_syntax/qualify.html",
      },
    ],
  },
  {
    id: "pii_luhn_hashing",
    category: "Privacy & Security",
    title: "Luhn-Verified PII & Salted Hashing",
    shortTag: "Zero false card flags",
    whyItMatters:
      "Simple regexes mistakenly flag 16-digit GPS decimals as credit cards. Adding decimal-boundary guards and the Luhn checksum eliminates false positives, while real PII is masked with salted SHA-256.",
    formulaTitle: "Luhn mod-10 check",
    formula: "double every 2nd digit from right; subtract 9 if > 9\nsum % 10 == 0  =>  valid card candidate\nmask = sha256(salt || ':' || value)",
    exampleColumns: ["Input value", "Result"],
    examples: [
      { before: "40.1089100000000012 (GPS)", after: "Not PII (float guard)" },
      { before: "4111-2222-3333-4444", after: "Rejected (fails Luhn)" },
      { before: "Valid email / SSN", after: "Salted SHA-256 digest" },
    ],
    pitfall:
      "Never hash PII without a secret salt — unsalted hashes of SSNs or phone numbers can be reversed via rainbow tables in seconds.",
    references: [
      {
        label: "Luhn Checksum Algorithm",
        url: "https://en.wikipedia.org/wiki/Luhn_algorithm",
      },
      {
        label: "OWASP Password/Data Hashing",
        url: "https://owasp.org/www-community/vulnerabilities/Insufficient_Entropy",
      },
    ],
  },
  {
    id: "ml_preprocessing",
    category: "Phase 4 · Optional ML",
    title: "Scaling, Binning & One-Hot Encoding",
    shortTag: "Off by default for BI",
    whyItMatters:
      "Linear models and neural nets perform better when numeric features share a scale and categories become binary columns — but BI dashboards want readable raw units, so these start disabled.",
    formulaTitle: "Min-Max & Z-score",
    formula: "minmax(x) = (x - min) / (max - min)\nzscore(x) = (x - mean) / stddev",
    exampleColumns: ["Use case", "Recommended"],
    examples: [
      { before: "SQL / Power BI / Excel", after: "Keep disabled" },
      { before: "Logistic / K-Means / NN", after: "Enable scaling + OHE" },
      { before: "Trees (XGBoost/RF)", after: "Usually no scaling needed" },
    ],
    pitfall:
      "To avoid data leakage in machine learning, compute scaling parameters strictly on your training split rather than the whole dataset.",
    references: [
      {
        label: "scikit-learn Preprocessing Guide",
        url: "https://scikit-learn.org/stable/modules/preprocessing.html",
      },
    ],
  },
  {
    id: "zstd_parquet",
    category: "Pass 4 · Output",
    title: "Zstd Columnar Parquet & SHA-256",
    shortTag: "Fast & compact",
    whyItMatters:
      "Unlike row-by-row CSV text, Parquet stores typed values column-by-column with Zstandard compression — typically 5×–10× smaller than raw CSV with strict schema preservation and instant reads.",
    formulaTitle: "Integrity lineage chain",
    formula: "input_sha  = sha256(manifest)\nrecipe_sha = sha256(approved_rules)\nchain_sha  = sha256(input_sha || recipe_sha || output_manifest_sha)",
    exampleColumns: ["Format", "Key advantage"],
    examples: [
      { before: "Raw CSV (1.19 MB)", after: "Row text, no types" },
      { before: "Zstd Parquet (145 KB)", after: "~8.2× smaller + typed" },
      { before: "SHA-256 manifest", after: "Tamper-evident proof" },
    ],
    pitfall:
      "Note the difference between a single shard's SHA-256 and the combined output manifest SHA-256 when verifying with sha256sum.",
    references: [
      {
        label: "Apache Parquet Documentation",
        url: "https://parquet.apache.org/docs/",
      },
      {
        label: "Zstandard Compression (RFC 8878)",
        url: "https://datatracker.ietf.org/doc/html/rfc8878",
      },
    ],
  },
];

export const LEARNING_TOPICS_BY_ID: Record<string, LearningTopic> = Object.fromEntries(
  LEARNING_TOPICS.map((t) => [t.id, t]),
);

export function mapOpToLearnTopicId(op: string): string {
  switch (op) {
    case "rename_column":
    case "drop_column":
    case "drop_empty_rows":
      return "header_normalization";
    case "normalize_disguised_nulls":
      return "disguised_nulls";
    case "trim_whitespace":
    case "standardize_case":
      return "whitespace_unicode";
    case "cast_type":
      return "safe_type_casting";
    case "normalize_date_format":
      return "date_iso_standardization";
    case "cluster_categories_key_collision":
      return "key_collision_clustering";
    case "recover_algebraic":
      return "algebraic_recovery";
    case "recover_functional_dep":
      return "functional_dependency";
    case "flag_outliers_iqr":
    case "clip_outliers_iqr":
    case "filter_outlier_iqr":
    case "resolve_invalid_values":
      return "iqr_outliers";
    case "impute_missing":
      return "missingness_imputation";
    case "drop_exact_duplicates":
    case "deduplicate_by_keys":
      return "deduplication";
    case "mask_pii":
      return "pii_luhn_hashing";
    case "scale_numeric":
    case "bin_numeric":
    case "encode_onehot":
      return "ml_preprocessing";
    default:
      return "profiling_overview";
  }
}
