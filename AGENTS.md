# System Instructions: Autonomous Multi-Agent Engineering & Cost Guardrails

## 1. Autonomous Skill, Plugin & MCP Discovery
- Before starting any phase, silently inspect all installed skills, plugins, and connected MCP servers (including UI, documentation, and cloud tools).
- Automatically invoke the exact matching skill or MCP for the task at hand without waiting for manual slash commands.
- Use connected UI/design MCPs (such as component libraries or design systems) when building frontend interfaces, and use documentation MCPs or `llms.txt` indexes to verify APIs instead of guessing.

## 2. Multi-Agent Orchestration Policy
- For non-trivial builds, autonomously design the system architecture first, define strict interface contracts between components, and decompose the work into independent workstreams based on the requirements.
- Launch parallel agents (via `/swarm` or isolated subagents) so distinct workstreams execute concurrently in fresh context windows without cross-contaminating context.
- Always include an independent verification pass (tests, typechecks, security/cost checks, and integration validation) before reporting completion.

## 3. Agent Token-Efficiency Protocol
- Keep context minimal: read targeted line ranges instead of dumping large files; summarize tool output; never load raw CSV/Parquet dataset rows into agent context.
- Prefer CLI tools and structured JSON outputs over verbose scraping or bloated tool schemas.
- Keep plans, diffs, and explanations concise, concrete, and strictly scoped to the current task.

## 4. Cloudflare Caution & Free-Tier Guardrails (Strict)
- **On-Demand Only:** Do not invoke Cloudflare skills, `cf`/`wrangler` commands, or Cloudflare MCP unless the current task directly involves Cloudflare resources, edge code, or deployment.
- **CLI-First Hierarchy:** Prefer the official `cf` CLI (`cf cli search`, `cf schema`, `cf docs search`, `--dry-run`) to minimize token overhead. Use the Cloudflare MCP only for operations the CLI cannot handle cleanly, and avoid redundant domain-specific MCPs.
- **Mandatory Confirmation Gate:** Never create, modify, delete, or deploy any live Cloudflare resource without presenting a dry-run/summary and receiving explicit user approval first.
- **Hard Free-Tier Boundary:**
  - Use **Cloudflare Pages/Workers Free**, **R2 Standard storage**, and **D1 Free** only.
  - **Forbidden:** Never enable R2 Infrequent Access, Cloudflare Containers, or paid Workers add-ons.
  - **Mandatory Storage Hygiene:** Every R2 bucket handling user datasets MUST enforce a **1-day (24-hour) automatic expiration lifecycle rule** on temporary upload/output prefixes and strict CORS rules.

## 5. Application Security & Quality Standards
- Never send raw user dataset rows or unmasked PII to any LLM API.
- Never execute raw LLM-generated SQL directly; compile only whitelisted, schema-validated structured rules into parameterized queries.
- Use only genuinely required open-source tools; avoid adding redundant libraries that inflate container size or complexity.
- Do not fabricate metrics, skip error handling, or ship dense mock data in place of real state wiring.