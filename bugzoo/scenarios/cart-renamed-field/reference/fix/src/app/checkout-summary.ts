import { computeTotals, type LineItem } from "../lib/cart";
import { formatPriceLabel } from "../lib/format";

export function checkoutSummary(items: LineItem[]): string[] {
  const totals = computeTotals(items);
  return [
    formatPriceLabel("Subtotal", totals.subtotalCents),
    formatPriceLabel("Tax", totals.taxCents),
    formatPriceLabel("Total", totals.totalCents),
  ];
}
