import { expect, it } from "vitest";
import { orderTotal } from "../src/lib/orders";

it("sums line items", () => {
  expect(orderTotal([{ sku: "a", price: 5, qty: 2 }, { sku: "b", price: 1, qty: 3 }])).toBe(13);
});
