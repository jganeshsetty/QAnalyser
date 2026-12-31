export interface ProjectStep {
  number: string;
  title: string;
  summary: string;
  detail: string;
}

export interface CoreFixCard {
  id: "missing" | "formatting" | "math" | "privacy";
  number: string;
  title: string;
  summary: string;
  exampleNote: string;
  columns: [string, string, string];
  rows: ReadonlyArray<{
    a: string;
    b: string;
    dirty: string;
    clean: string;
    why: string;
  }>;
}

export interface MarqueeItem {
  id: string;
  label: string;
  category: string;
  description: string;
}

export interface PrivacyRule {
  number: string;
  title: string;
  summary: string;
  highlightLines: number[];
}

export type FaqCategory = "All" | "Getting started" | "Cleaning" | "Privacy" | "Files";

export interface FaqItem {
  id: string;
  category: Exclude<FaqCategory, "All">;
  question: string;
  answer: string;
}

export interface FileSizeTier {
  tier: "small" | "large" | "custom";
  title: string;
  summary: string;
  speedLabel: string;
  workerLabel: string;
}

export interface FooterColumn {
  heading: string;
  links: ReadonlyArray<{
    label: string;
    href: string;
    external?: boolean;
    action?: "workspace" | "history";
  }>;
}

export const PROJECT_STEPS: ProjectStep[] = [
  {
    number: "01",
    title: "Upload CSV or ZIP archive",
    summary:
      "Best for cleaning CSV and Excel (.xlsx) files — upload a .csv file directly or zip your dataset folder into a .zip archive under 1 GB. You see column names right away while uploading.",
    detail: "CSV & ZIP formats prioritized · No account needed.",
  },
  {
    number: "02",
    title: "Verify & clean (> 90% accuracy)",
    summary:
      "QAnalysis catches blank cells, broken text like N/A or ERROR, duplicates, messy dates, and private fields at > 90% verified accuracy — with safety checks and optional rule review.",
    detail: "Follow every step & self-correction live.",
  },
  {
    number: "03",
    title: "Download clean data & report",
    summary:
      "Get a single ZIP containing per-table cleaned Parquet files, ready-to-open CSV, SHA-256 verification hashes, and a plain-English report explaining every fix.",
    detail: "Everything auto-deletes after 12 hours.",
  },
];

export const PROCESS_OVERVIEW_ROWS: ReadonlyArray<{
  step: string;
  title: string;
  subtitle: string;
}> = [
  {
    step: "01",
    title: "Quick file check",
    subtitle: "Reads headers and column types before cleaning starts",
  },
  {
    step: "02",
    title: "Spot messy values",
    subtitle: "Finds empty cells, error text, typos, and private info",
  },
  {
    step: "03",
    title: "Apply safe fixes",
    subtitle: "Fixes formatting and fills missing math without altering good rows",
  },
  {
    step: "04",
    title: "Ready to download",
    subtitle: "Checks every rule passed and packages your clean folder",
  },
];

export const CORE_FIX_CARDS: CoreFixCard[] = [
  {
    id: "missing",
    number: "01",
    title: "Missing & broken values",
    summary:
      "Text placeholders like N/A, ERROR, or #VALUE! break charts and formulas. QAnalysis cleans them into proper blank cells so math works again.",
    exampleNote: "Simple example showing how error words are cleaned:",
    columns: ["Product", "Category", "Price"],
    rows: [
      { a: "Notebook", b: "Office", dirty: "\"N/A\"", clean: "Empty (clean)", why: "Placeholder text removed" },
      { a: "Pen Pack", b: "Office", dirty: "\"ERROR\"", clean: "Empty (clean)", why: "Error string cleared" },
      { a: "Desk Lamp", b: "Home", dirty: "\"$24.50\"", clean: "24.50", why: "Exact price kept" },
    ],
  },
  {
    id: "formatting",
    number: "02",
    title: "Formatting, dates & typos",
    summary:
      "Removes stray spaces, standardizes mixed date styles into one clean format (YYYY-MM-DD), and tidies inconsistent capitalization.",
    exampleNote: "Simple example showing consistent dates and labels:",
    columns: ["City", "Joined Date", "Status"],
    rows: [
      { a: "  mumbai  ", b: "01/05/2026", dirty: "\"active \"", clean: "Active · 2026-01-05", why: "Spaces trimmed & date unified" },
      { a: "DELHI", b: "2026.02.14", dirty: "\"ACTIVE\"", clean: "Active · 2026-02-14", why: "Consistent casing" },
      { a: "pune", b: "Feb 20, 2026", dirty: "\"pending\"", clean: "Pending · 2026-02-20", why: "Same format across rows" },
    ],
  },
  {
    id: "math",
    number: "03",
    title: "Exact numbers & duplicates",
    summary:
      "Removes exact duplicate rows, fills missing numbers when a row formula proves the right answer (price × quantity = total), and never rounds valid decimals.",
    exampleNote: "Simple example showing exact row math instead of guessing:",
    columns: ["Unit Price", "Quantity", "Total"],
    rows: [
      { a: "12.50", b: "4", dirty: "Blank", clean: "50.00", why: "Solved by 12.50 × 4" },
      { a: "8.00", b: "3", dirty: "Blank", clean: "24.00", why: "Solved by 8.00 × 3" },
      { a: "5.50", b: "2", dirty: "11.00", clean: "11.00", why: "Good values untouched" },
    ],
  },
  {
    id: "privacy",
    number: "04",
    title: "Private details protected",
    summary:
      "Detects emails, phone numbers, and card numbers so you can safely hide or hash them before sharing — without falsely flagging normal IDs or coordinates.",
    exampleNote: "Simple example showing safe masking before export:",
    columns: ["Field", "Example Value", "Result"],
    rows: [
      { a: "Email", b: "alex@example.com", dirty: "Visible", clean: "Hidden hash", why: "Protected safely" },
      { a: "Latitude", b: "12.9716", dirty: "Looks numeric", clean: "12.9716", why: "Coordinates kept safe" },
      { a: "Order ID", b: "ORD-1042", dirty: "Normal ID", clean: "ORD-1042", why: "Not touched" },
    ],
  },
];

export const MARQUEE_ROWS: MarqueeItem[][] = [
  [
    { id: "csv", label: "CSV (Priority)", category: "File", description: "Primary supported format — ideal for spreadsheets and tabular exports under 1 GB." },
    { id: "zip", label: "ZIP archives (Priority)", category: "Archive", description: "Recommended: pack CSV or Excel files into a .zip for 3x–5x faster upload and per-table cleaning." },
    { id: "xlsx", label: "Excel (.xlsx)", category: "File", description: "Modern Excel workbooks cleaned safely with leading zeros and decimals preserved." },
    { id: "tsv", label: "TSV", category: "File", description: "Tab-separated text exports from databases and tools." },
    { id: "parquet", label: "Parquet", category: "File", description: "Fast, compact file format for analytics tools." },
    { id: "json", label: "JSON", category: "File", description: "Structured data lists flattened into clean rows and columns." },
    { id: "jsonl", label: "JSONL", category: "File", description: "Line-by-line JSON logs combined into one clean table." },
    { id: "gz", label: "GZIP (.gz)", category: "Archive", description: "Compressed CSV files read directly without slow unpacking." },
  ],
  [
    { id: "trim", label: "Extra spaces", category: "Clean", description: "Removes accidental spaces before, after, or inside text." },
    { id: "nulls", label: "Error words", category: "Clean", description: "Turns N/A, ERROR, and #VALUE! into true empty cells." },
    { id: "dates", label: "Unified dates", category: "Clean", description: "Converts different date styles into one clean YYYY-MM-DD format." },
    { id: "types", label: "Correct types", category: "Clean", description: "Keeps whole numbers whole and decimals exact." },
    { id: "dedup", label: "Remove duplicates", category: "Clean", description: "Drops exact repeated rows safely while keeping real records." },
    { id: "typos", label: "Tidy labels", category: "Clean", description: "Groups slight spelling or case mismatches into clean categories." },
    { id: "outliers", label: "Flag extremes", category: "Safety", description: "Highlights unusual spikes in the report instead of silently deleting them." },
    { id: "math", label: "Solve missing math", category: "Smart", description: "Fills missing totals or unit prices when row math proves the answer." },
  ],
  [
    { id: "report", label: "Easy report", category: "Output", description: "Plain-English summary listing every fix that was made." },
    { id: "csv-out", label: "Cleaned CSV", category: "Output", description: "Open right away in Excel, Google Sheets, or any editor." },
    { id: "pq-out", label: "Compact Parquet", category: "Output", description: "Much smaller and faster to load in Python, BI, or SQL tools." },
    { id: "bundle", label: "Full ZIP download", category: "Output", description: "Everything bundled neatly together in one download." },
    { id: "privacy-out", label: "Mask private info", category: "Privacy", description: "Hide or hash emails, phone numbers, and card numbers before sharing." },
    { id: "zero-ai", label: "Zero raw rows to AI", category: "Privacy", description: "Your actual table rows are never sent to third-party AI services." },
    { id: "auto-del", label: "12-hour delete", category: "Privacy", description: "Temporary files clean themselves up automatically." },
    { id: "learn", label: "Built-in guide", category: "Learn", description: "Simple side cards explain what each cleaning step is doing." },
  ],
];

export const PRIVACY_RULES: PrivacyRule[] = [
  {
    number: "01",
    title: "Your rows never go to AI",
    summary: "Only simple column summaries (like file type or empty-cell count) are checked. Your private rows stay private.",
    highlightLines: [1, 2, 3, 4],
  },
  {
    number: "02",
    title: "Only safe, approved actions",
    summary: "Cleaning steps come from a fixed safe checklist. No unpredictable code or surprise scripts touch your file.",
    highlightLines: [5, 6, 7, 8],
  },
  {
    number: "03",
    title: "> 90% verified cleaning accuracy",
    summary: "Every job passes automated DuckDB verification gates so valid decimals, leading-zero IDs, and unique rows are never corrupted.",
    highlightLines: [9, 10, 11, 12],
  },
  {
    number: "04",
    title: "Automatic cleanup after 12 hours",
    summary: "Your uploaded files and cleaned downloads are removed automatically with a 24-hour cloud backup expiry rule.",
    highlightLines: [13, 14, 15, 16],
  },
];

export const POLICY_YAML_LINES: string[] = [
  "privacy:",
  "  send_raw_rows_to_ai: false",
  "  instant_browser_preview: true",
  "  protect_private_fields: true",
  "safety:",
  "  approved_rules_only: true",
  "  allow_random_scripts: false",
  "  show_every_step_live: true",
  "accuracy:",
  "  verified_accuracy_target: \">90%\"",
  "  keep_exact_decimals: true",
  "  flag_unusual_values: true",
  "cleanup:",
  "  auto_delete_after_hours: 12",
  "  cloud_backup_expiry_hours: 24",
  "  require_user_account: false",
];

export function estimateJobTier(sizeMb: number): FileSizeTier {
  const mb = Math.max(1, sizeMb);
  if (mb < 1024) {
    return {
      tier: "small",
      title: "Standard (under 1 GB)",
      summary: "Runs immediately on our live cloud SaaS server for everyday CSV, Excel, and ZIP files.",
      speedLabel: "Finishes in seconds to a few minutes",
      workerLabel: "Live cloud SaaS worker",
    };
  }
  if (mb <= 102400) {
    return {
      tier: "large",
      title: "Large files (1 GB – 100 GB)",
      summary: "Configured for AWS Batch Spot, though AWS is not accepting the Spot quota increase request.",
      speedLabel: "Use local workstation mode today",
      workerLabel: "AWS Batch Spot (awaiting quota)",
    };
  }
  return {
    tier: "custom",
    title: "Over 100 GB",
    summary: "Clone QAnalyser from GitHub and run the out-of-core DuckDB engine directly on your computer.",
    speedLabel: "No upload time — local SSD speed",
    workerLabel: "Local GitHub workstation",
  };
}

export const FAQ_CATEGORIES: FaqCategory[] = [
  "All",
  "Getting started",
  "Cleaning",
  "Privacy",
  "Files",
];

export const FAQ_ITEMS: FaqItem[] = [
  {
    id: "q1",
    category: "Getting started",
    question: "Do I need to create an account or sign in?",
    answer:
      "No. Click Start Cleaning, pick your file or folder, and begin right away. Your session stays private in your browser while the job runs.",
  },
  {
    id: "q2",
    category: "Getting started",
    question: "What do I get when cleaning finishes?",
    answer:
      "You can download a single ZIP folder containing your cleaned CSV (opens in Excel), a compact Parquet file (fast for data tools), and a simple report showing every fix made.",
  },
  {
    id: "q3",
    category: "Cleaning",
    question: "Can I check the changes & take precautions before cleaning?",
    answer:
      "Yes. Keep 'Review rules before cleaning' enabled so you can inspect auto-detected PII hashing (for example if a city column holds a stray email) or toggle optional ML scaling columns. Always keep an unlocked copy of password-protected Excel/ZIP files.",
  },
  {
    id: "q4",
    category: "Cleaning",
    question: "How accurate is the cleaning process?",
    answer:
      "QAnalysis delivers > 90% verified cleaning accuracy across schema separation, duplicates, missing placeholders, types, and math recovery. Valid decimals like 12.50 stay exact, leading-zero IDs stay text, and DuckDB checks verify every run.",
  },
  {
    id: "q5",
    category: "Privacy",
    question: "Is my data sent to any AI service?",
    answer:
      "No raw dataset rows or cell values are ever sent to AI APIs (0 raw rows exposed). Only anonymous schema metadata and quality counts are checked, and uploaded files never go to model training.",
  },
  {
    id: "q6",
    category: "Privacy",
    question: "How long do you store my uploaded and cleaned files?",
    answer:
      "Files are deleted automatically after 12 hours, with an extra 24-hour cloud cleanup rule to make sure nothing stays stored longer than needed.",
  },
  {
    id: "q7",
    category: "Files",
    question: "What file types should I upload for the best results?",
    answer:
      "QAnalysis is best for CSV (.csv) and Excel (.xlsx) datasets — and we strongly recommend zipping your CSV/Excel files or multi-table folders into a .zip archive under 1 GB. TSV, Parquet, JSON, JSONL, and GZIP (.gz) files are also supported.",
  },
  {
    id: "q8",
    category: "Files",
    question: "What happens if my file is larger than 1 GB?",
    answer:
      "Larger files automatically upload in safe chunks that can resume if your internet drops, and route to a larger on-demand cloud worker when available.",
  },
];

export function filterFaqItems(
  items: FaqItem[],
  category: FaqCategory,
  query: string,
): FaqItem[] {
  const q = query.trim().toLowerCase();
  return items.filter((item) => {
    if (category !== "All" && item.category !== category) return false;
    if (!q) return true;
    return (
      item.question.toLowerCase().includes(q) ||
      item.answer.toLowerCase().includes(q) ||
      item.category.toLowerCase().includes(q)
    );
  });
}

export const FOOTER_COLUMNS: FooterColumn[] = [
  {
    heading: "Product",
    links: [
      { label: "Start Cleaning", href: "/workspace", action: "workspace" },
      { label: "How it works", href: "#how-it-works" },
      { label: "What it fixes", href: "#features" },
      { label: "Saved jobs", href: "#history", action: "history" },
    ],
  },
  {
    heading: "Details",
    links: [
      { label: "Supported files", href: "#formats" },
      { label: "File size guide", href: "#sizes" },
      { label: "FAQ", href: "#faq" },
    ],
  },
  {
    heading: "Privacy",
    links: [
      { label: "Safety rules", href: "#privacy" },
      { label: "12-hour deletion", href: "#faq" },
      { label: "No AI row sharing", href: "#privacy" },
    ],
  },
  {
    heading: "Links",
    links: [
      { label: "GitHub", href: "https://github.com/jganeshsetty/QAnalyser", external: true },
      { label: "Back to top", href: "#top" },
    ],
  },
];
