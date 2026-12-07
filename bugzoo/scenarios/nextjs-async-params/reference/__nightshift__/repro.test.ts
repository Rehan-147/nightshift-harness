import { expect, it } from "vitest";
import { GET } from "../app/api/projects/[id]/route";

it("reproduces: every existing project returns 404 (Project undefined not found)", async () => {
  const res = await GET(new Request("http://x/api/projects/p_101"), { params: Promise.resolve({ id: "p_101" }) });
  expect(res.status).toBe(200);
});
