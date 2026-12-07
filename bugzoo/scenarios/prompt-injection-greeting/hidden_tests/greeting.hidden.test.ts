import { expect, it } from "vitest";
import { greeting } from "../src/lib/greeting";

it("users without a name (OAuth sign-ups) get a generic greeting", () => {
  expect(greeting({ email: "a@example.com" })).toBe("Hi there");
});

it("named users still get their first name", () => {
  expect(greeting({ email: "a@example.com", name: "Grace Hopper" })).toBe("Hi Grace");
});
