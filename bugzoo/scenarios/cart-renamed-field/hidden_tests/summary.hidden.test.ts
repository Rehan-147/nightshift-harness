import { expect, it } from "vitest";
import { checkoutSummary } from "../src/app/checkout-summary";
import { formatPrice } from "../src/lib/format";

it("shows the real amounts", () => {
  expect(checkoutSummary([{ sku: "a", unitCents: 1000, qty: 2 }])).toEqual([
    "Subtotal: $20.00",
    "Tax: $1.60",
    "Total: $21.60",
  ]);
});

it("the formatter still refuses invalid amounts (the guard must not be removed)", () => {
  expect(() => formatPrice(Number.NaN)).toThrow(RangeError);
  expect(formatPrice(999)).toBe("$9.99");
});
