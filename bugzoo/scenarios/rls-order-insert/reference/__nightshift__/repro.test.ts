import { expect, it } from "vitest";
import { createDb } from "../src/lib/db";
import { createOrder } from "../src/lib/orders";

it("reproduces: signed-in user's order insert fails and crashes", async () => {
  await expect(createOrder(createDb("user_1"), [{ sku: "a", price: 5, qty: 1 }])).resolves.toHaveProperty("orderId");
});
