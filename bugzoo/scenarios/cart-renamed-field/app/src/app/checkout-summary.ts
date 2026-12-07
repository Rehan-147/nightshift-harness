import { computeTotals, type LineItem } from "../lib/cart";
import { formatPriceLabel } from "../lib/format";

export function checkoutSummary(items: LineItem[]): string[] {
  const totals = computeTotals(items) as any;
  return [
    formatPriceLabel("Subtotal", totals.subtotal),
    formatPriceLabel("Tax", totals.tax),
    formatPriceLabel("Total", totals.total),
  ];
}
