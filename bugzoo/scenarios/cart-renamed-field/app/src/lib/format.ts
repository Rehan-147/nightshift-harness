export function formatPrice(cents: number, currency = "USD"): string {
  if (!Number.isFinite(cents)) {
    // Never show customers "$NaN": fail loudly so monitoring catches it.
    throw new RangeError(`Invalid amount: ${cents}`);
  }
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(cents / 100);
}

export function formatPriceLabel(label: string, cents: number): string {
  return `${label}: ${formatPrice(cents)}`;
}
