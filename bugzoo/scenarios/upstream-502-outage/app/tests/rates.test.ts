import { expect, it } from "vitest";
import { fetchRate } from "../src/lib/rates";

function fakeFetch(status: number, body: unknown): typeof fetch {
  return (async () =>
    new Response(JSON.stringify(body), { status, statusText: status === 200 ? "OK" : "Bad Gateway" })) as typeof fetch;
}

it("returns the rate", async () => {
  await expect(fetchRate("EUR", fakeFetch(200, { rates: { EUR: 0.92 } }))).resolves.toBe(0.92);
});

it("reports upstream failures clearly", async () => {
  await expect(fetchRate("EUR", fakeFetch(502, {}))).rejects.toThrow("Request failed with status 502");
});
