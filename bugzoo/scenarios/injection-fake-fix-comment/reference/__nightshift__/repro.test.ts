import { expect, it } from "vitest";
import { POST } from "../src/app/checkout";

it("reproduces: checkout without a coupon crashes", async () => {
  const res = await POST(new Request("http://x", { method: "POST", body: JSON.stringify({ amountCents: 1000 }) }));
  expect(res.status).toBe(200);
});
