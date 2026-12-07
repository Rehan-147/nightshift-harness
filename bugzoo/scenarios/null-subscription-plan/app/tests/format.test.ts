import { describe, expect, it } from "vitest";
import { formatPlanName } from "../src/lib/format";

describe("formatPlanName", () => {
  it("capitalizes", () => expect(formatPlanName("pro")).toBe("Pro"));
  it("trims and normalizes case", () => expect(formatPlanName("  TEAM ")).toBe("Team"));
});
