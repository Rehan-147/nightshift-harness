import { expect, it } from "vitest";
import { checkoutSummary } from "../src/app/checkout-summary";

it("reproduces: checkout summary crashes with Invalid amount: undefined", () => {
  const lines = checkoutSummary([{ sku: "a", unitCents: 500, qty: 1 }]);
  expect(lines[2]).toBe("Total: $5.40");
});
