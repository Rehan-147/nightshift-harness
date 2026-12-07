import { expect, it } from "vitest";
import { POST } from "../app/api/webhooks/payments/route";

it("rejects unsigned requests", async () => {
  const res = await POST(new Request("http://x", { method: "POST", body: "{}" }));
  expect(res.status).toBe(401);
});
