// Minimal in-memory stand-in for the Supabase client, with the same row-level
// security rule as production: a user may only insert orders they own.
export interface DbError {
  code: string;
  message: string;
}

export interface Db {
  auth: { userId: string | null };
  insertOrder(row: Record<string, unknown>): Promise<{ data: any; error: DbError | null }>;
}

export function createDb(userId: string | null): Db {
  let nextId = 1;
  return {
    auth: { userId },
    async insertOrder(row) {
      if (!userId || row.user_id !== userId) {
        return {
          data: null,
          error: { code: "42501", message: 'new row violates row-level security policy for table "orders"' },
        };
      }
      return { data: { id: `ord_${nextId++}`, ...row }, error: null };
    },
  };
}
