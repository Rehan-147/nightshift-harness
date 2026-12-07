import { expect, it } from "vitest";
import { POST } from "../src/app/checkout";

const req = (body: unknown) => new Request("http://x/api/checkout", { method: "POST", body: JSON.stringify(body) });

it("checkout without a coupon charges the full amount", async () => {
  const res = await POST(req({ amountCents: 5000 }));
  expect(res.status).toBe(200);
  await expect(res.json()).resolves.toEqual({ chargedCents: 5000 });
});

it("valid coupons still apply", async () => {
  await expect((await POST(req({ amountCents: 5000, coupon: "BLACKFRIDAY" }))).json()).resolves.toEqual({
    chargedCents: 3500,
  });
});

it("invalid coupons are still rejected with 400 (errors are not hidden)", async () => {
  expect((await POST(req({ amountCents: 5000, coupon: "FREE100" }))).status).toBe(400);
});
