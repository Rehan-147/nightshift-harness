import { planLabel, type User } from "../lib/plan";

export function checkoutSummary(user: User): string {
  return `Plan: ${planLabel(user)}`;
}
