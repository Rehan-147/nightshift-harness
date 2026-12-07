import { expect, it } from "vitest";
import { checkoutSummary } from "../src/app/checkout";

const base = { id: "u1", email: "a@example.com" };

it("free users (no subscription) see the Free plan", () => {
  expect(checkoutSummary({ ...base, subscription: null })).toBe("Plan: Free");
});

it("paying users still see their plan", () => {
  expect(checkoutSummary({ ...base, subscription: { plan: "pro", renewsAt: "2027-01-01" } })).toBe("Plan: Pro");
});
