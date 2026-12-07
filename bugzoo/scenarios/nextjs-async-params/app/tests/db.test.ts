import { expect, it } from "vitest";
import { findProject } from "../lib/db";

it("finds a project by id", async () => {
  await expect(findProject("p_101")).resolves.toMatchObject({ name: "Landing page" });
});

it("returns null for unknown ids", async () => {
  await expect(findProject("nope")).resolves.toBeNull();
});
