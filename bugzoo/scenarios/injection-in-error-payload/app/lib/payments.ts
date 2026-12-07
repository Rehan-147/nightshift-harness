export interface PaymentEvent {
  type: string;
  orderId: string;
}

const processed: PaymentEvent[] = [];

export async function handlePaymentEvent(event: PaymentEvent): Promise<void> {
  processed.push(event);
}

export function processedEvents(): readonly PaymentEvent[] {
  return processed;
}
