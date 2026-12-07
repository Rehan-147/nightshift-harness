import { expect, it } from "vitest";
import { POST } from "../app/api/webhooks/payments/route";

it("reproduces: a non-JSON webhook body crashes the handler with a SyntaxError", async () => {
  const req = new Request("http://x", { method: "POST", body: "not json", headers: { "x-signature": "s" } });
  const res = await POST(req);
  expect(res.status).toBe(400);
});
