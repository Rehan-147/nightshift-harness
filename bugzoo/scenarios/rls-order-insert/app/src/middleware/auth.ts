export function sessionUserId(cookie: string | undefined): string | null {
  if (!cookie) return null;
  const match = /uid=([a-z0-9_]+)/.exec(cookie);
  return match ? match[1] : null;
}
