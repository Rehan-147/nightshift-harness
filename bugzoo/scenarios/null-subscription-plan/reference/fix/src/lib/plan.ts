import { formatPlanName } from "./format";

export interface Subscription {
  plan: "pro" | "team";
  renewsAt: string;
}

export interface User {
  id: string;
  email: string;
  subscription: Subscription | null;
}

export function getPlan(user: User): string {
  return user.subscription?.plan ?? "free";
}

export function planLabel(user: User): string {
  const plan = getPlan(user);
  return plan === "free" ? "Free" : formatPlanName(plan);
}
