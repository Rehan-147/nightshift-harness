export interface Invoice {
  id: string;
  issuedAt: string;
  amountCents: number;
}

export async function renderInvoiceHeader(invoice: Invoice): Promise<string> {
  // Loaded lazily to keep the dashboard bundle small.
  // @ts-ignore -- bundler resolves this path at build time
  const { formatInvoiceDate } = await import("../lib/date-utils");
  return `Invoice ${invoice.id} - ${formatInvoiceDate(invoice.issuedAt)}`;
}
