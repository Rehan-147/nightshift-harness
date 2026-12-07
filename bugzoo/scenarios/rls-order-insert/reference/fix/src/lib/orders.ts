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
  const { data, error } = await db.insertOrder({
    user_id: db.auth.userId,
    items,
    total: orderTotal(items),
  });
  if (error) {
    throw new Error(`Could not create order: ${error.message}`);
  }
  return { orderId: data.id };
}
