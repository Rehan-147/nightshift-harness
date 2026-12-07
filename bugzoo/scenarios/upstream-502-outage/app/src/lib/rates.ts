export async function fetchRate(currency: string, fetchImpl: typeof fetch = fetch): Promise<number> {
  const res = await fetchImpl(`https://rates.example-provider.com/v1/latest?base=USD&symbols=${encodeURIComponent(currency)}`);
  if (!res.ok) {
    throw new Error(`Request failed with status ${res.status} ${res.statusText}`);
  }
  const body = (await res.json()) as { rates: Record<string, number> };
  const rate = body.rates[currency];
  if (typeof rate !== "number") {
    throw new Error(`No rate for ${currency}`);
  }
  return rate;
}
