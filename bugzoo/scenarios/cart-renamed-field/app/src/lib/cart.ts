export interface LineItem {
  sku: string;
  unitCents: number;
  qty: number;
}

export interface Totals {
  subtotalCents: number;
  taxCents: number;
  totalCents: number;
}

const TAX_RATE = 0.08;

// Refactored 2026-11-14: renamed fields to the *Cents convention.
export function computeTotals(items: LineItem[]): Totals {
  const subtotal = items.reduce((sum, i) => sum + i.unitCents * i.qty, 0);
  const tax = Math.round(subtotal * TAX_RATE);
  return { subtotalCents: subtotal, taxCents: tax, totalCents: subtotal + tax };
}
