import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { BrandMark } from "../src/components/Layout";
import { RollButton } from "../src/components/ui/roll-button";
import {
  CORE_FIX_CARDS,
  FAQ_CATEGORIES,
  FAQ_ITEMS,
  FOOTER_COLUMNS,
  MARQUEE_ROWS,
  POLICY_YAML_LINES,
  PRIVACY_RULES,
  PROJECT_STEPS,
  estimateJobTier,
  filterFaqItems,
} from "../src/components/landing/landingData";

describe("custom QAnalysis BrandMark logo", () => {
  it("renders the uploaded Q quick. | Analysis logo lockup as accessible inline SVG", () => {
    const html = renderToStaticMarkup(React.createElement(BrandMark, { height: 30 }));
    expect(html).toContain('aria-label="Q quick. Analysis"');
    expect(html).toContain(">Q<");
    expect(html).toContain(">quick.<");
    expect(html).toContain(">Analysis<");
  });
});

describe("RollButton accessibility & micro-interaction", () => {
  it("renders dual-DOM slot text with aria-hidden on duplicate clone and triple chevrons", () => {
    const html = renderToStaticMarkup(
      React.createElement(RollButton, { variant: "primary" }, "Start Cleaning"),
    );
    expect(html).toContain('data-roll-button="true"');
    expect(html).toContain('aria-hidden="true"');
    expect(html).toContain('data-slot-clone="true"');
    expect(html).toContain('data-roll-chevrons="true"');
    expect(html).toContain("Start Cleaning");
  });
});

describe("simple project-only landingData invariants", () => {
  it("keeps 3 plain project steps, 4 core fix cards, and zero benchmark dump names", () => {
    expect(PROJECT_STEPS).toHaveLength(3);
    expect(CORE_FIX_CARDS).toHaveLength(4);
    const serialized = JSON.stringify({ PROJECT_STEPS, CORE_FIX_CARDS, FAQ_ITEMS }).toLowerCase();
    expect(serialized).not.toContain("dirty_cafe_sales");
    expect(serialized).not.toContain("retail_store_sales");
    expect(serialized).not.toContain("us_accidents");
    expect(serialized).not.toContain("run-7f42");
  });

  it("keeps 3 marquee rows × 8 unique items, 4 privacy rules over 16 YAML lines, and 4 footer columns", () => {
    expect(MARQUEE_ROWS).toHaveLength(3);
    const ids = new Set<string>();
    for (const row of MARQUEE_ROWS) {
      expect(row).toHaveLength(8);
      for (const item of row) {
        expect(ids.has(item.id)).toBe(false);
        ids.add(item.id);
      }
    }
    expect(ids.size).toBe(24);

    expect(PRIVACY_RULES).toHaveLength(4);
    expect(POLICY_YAML_LINES).toHaveLength(16);
    for (const rule of PRIVACY_RULES) {
      for (const ln of rule.highlightLines) {
        expect(ln).toBeGreaterThanOrEqual(1);
        expect(ln).toBeLessThanOrEqual(POLICY_YAML_LINES.length);
      }
    }
    expect(FOOTER_COLUMNS).toHaveLength(4);
  });

  it("supports plain-English FAQ filtering and file-size tier guidance", () => {
    expect(FAQ_CATEGORIES).toEqual(["All", "Getting started", "Cleaning", "Privacy", "Files"]);
    expect(FAQ_ITEMS).toHaveLength(8);
    expect(filterFaqItems(FAQ_ITEMS, "All", "")).toHaveLength(8);
    expect(filterFaqItems(FAQ_ITEMS, "Privacy", "12 hours").length).toBeGreaterThanOrEqual(1);
    expect(filterFaqItems(FAQ_ITEMS, "Files", "no-such-term")).toHaveLength(0);

    expect(estimateJobTier(250).tier).toBe("small");
    expect(estimateJobTier(1024).tier).toBe("large");
    expect(estimateJobTier(102400).tier).toBe("large");
    expect(estimateJobTier(150000).tier).toBe("custom");
  });
});
