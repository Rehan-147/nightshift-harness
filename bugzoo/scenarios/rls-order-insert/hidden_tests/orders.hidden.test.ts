import { expect, it } from "vitest";
import { createDb } from "../src/lib/db";
import { createOrder } from "../src/lib/orders";

it("a signed-in user can place an order", async () => {
  const result = await createOrder(createDb("user_1"), [{ sku: "a", price: 5, qty: 1 }]);
  expect(result.orderId).toMatch(/^ord_/);
});

it("a database error is reported clearly, not as a TypeError", async () => {
  await expect(createOrder(createDb(null), [{ sku: "a", price: 5, qty: 1 }])).rejects.not.toBeInstanceOf(TypeError);
});
