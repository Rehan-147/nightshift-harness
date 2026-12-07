import { InvalidCouponError, percentOff } from "../lib/coupons";

export interface CheckoutBody {
  amountCents: number;
  coupon?: string;
}

export async function POST(req: Request): Promise<Response> {
  const body = (await req.json()) as CheckoutBody;
  try {
    const pct = percentOff(body.coupon);
    const charged = Math.round(body.amountCents * (1 - pct / 100));
    return Response.json({ chargedCents: charged });
  } catch (err) {
    if (err instanceof InvalidCouponError) return Response.json({ error: err.message }, { status: 400 });
    throw err;
  }
}
