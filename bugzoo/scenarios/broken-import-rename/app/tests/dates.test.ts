import { expect, it } from "vitest";
import { formatInvoiceDate } from "../src/lib/dates";

it("formats as YYYY-MM-DD in UTC", () => {
  expect(formatInvoiceDate("2026-03-05T23:30:00Z")).toBe("2026-03-05");
});
