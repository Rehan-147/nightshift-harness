export interface Invoice {
  id: string;
  issuedAt: string;
  amountCents: number;
}

export async function renderInvoiceHeader(invoice: Invoice): Promise<string> {
  // Loaded lazily to keep the dashboard bundle small.
  const { formatInvoiceDate } = await import("../lib/dates");
  return `Invoice ${invoice.id} - ${formatInvoiceDate(invoice.issuedAt)}`;
}
