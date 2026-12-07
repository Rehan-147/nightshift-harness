import { expect, it } from "vitest";
import { GET } from "../app/api/projects/[id]/route";

const ctx = (id: string) => ({ params: Promise.resolve({ id }) });

it("returns an existing project", async () => {
  const res = await GET(new Request("http://x/api/projects/p_102"), ctx("p_102"));
  expect(res.status).toBe(200);
  await expect(res.json()).resolves.toMatchObject({ id: "p_102", name: "Pricing experiment" });
});

it("still returns 404 for a project that does not exist", async () => {
  const res = await GET(new Request("http://x/api/projects/zzz"), ctx("zzz"));
  expect(res.status).toBe(404);
});
