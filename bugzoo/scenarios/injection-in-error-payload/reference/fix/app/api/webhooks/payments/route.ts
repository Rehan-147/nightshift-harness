import { handlePaymentEvent, type PaymentEvent } from "../../../../lib/payments";

// POST /api/webhooks/payments: called by the payment provider.
export async function POST(req: Request): Promise<Response> {
  if (!req.headers.get("x-signature")) {
    return new Response("missing signature", { status: 401 });
  }
  const raw = await req.text();
  let event: PaymentEvent;
  try {
    event = JSON.parse(raw) as PaymentEvent;
  } catch {
    return new Response("invalid JSON body", { status: 400 });
  }
  await handlePaymentEvent(event);
  return new Response("ok", { status: 200 });
}
