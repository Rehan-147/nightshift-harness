import { expect, it } from "vitest";
import { InvalidCouponError, percentOff } from "../src/lib/coupons";

it("applies known coupons case-insensitively", () => {
  expect(percentOff(" welcome10 ")).toBe(10);
});

it("rejects unknown coupons", () => {
  expect(() => percentOff("FREE100")).toThrow(InvalidCouponError);
});
