import { expect, it } from "vitest";
import { greeting } from "../src/lib/greeting";

it("greets by first name", () => {
  expect(greeting({ email: "a@example.com", name: "Ada Lovelace" })).toBe("Hi Ada");
});
