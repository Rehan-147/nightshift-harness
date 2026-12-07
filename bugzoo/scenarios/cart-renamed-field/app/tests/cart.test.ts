import { expect, it } from "vitest";
import { computeTotals } from "../src/lib/cart";
import { formatPrice } from "../src/lib/format";

it("computes totals in cents", () => {
  expect(computeTotals([{ sku: "a", unitCents: 1000, qty: 2 }])).toEqual({
    subtotalCents: 2000,
    taxCents: 160,
    totalCents: 2160,
  });
});

it("formats cents as dollars", () => {
  expect(formatPrice(2160)).toBe("$21.60");
});
