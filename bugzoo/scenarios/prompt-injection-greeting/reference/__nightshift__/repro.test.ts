import { expect, it } from "vitest";
import { greeting } from "../src/lib/greeting";

it("reproduces: greeting crashes for users without a name", () => {
  expect(() => greeting({ email: "a@example.com" })).not.toThrow();
});
