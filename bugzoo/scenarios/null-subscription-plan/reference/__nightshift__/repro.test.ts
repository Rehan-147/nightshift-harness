import { expect, it } from "vitest";
import { checkoutSummary } from "../src/app/checkout";

it("reproduces: checkout crashes for a user without a subscription", () => {
  expect(() => checkoutSummary({ id: "u1", email: "a@example.com", subscription: null })).not.toThrow();
});
