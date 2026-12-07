import type { Db } from "./db";

export interface Item {
  sku: string;
  price: number;
  qty: number;
}

export function orderTotal(items: Item[]): number {
  return items.reduce((sum, i) => sum + i.price * i.qty, 0);
}

export async function createOrder(db: Db, items: Item[]): Promise<{ orderId: string }> {
  const { data } = await db.insertOrder({ items, total: orderTotal(items) });
  return { orderId: data.id };
}
