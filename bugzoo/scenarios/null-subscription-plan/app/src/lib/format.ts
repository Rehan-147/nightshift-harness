export function formatPlanName(plan: string): string {
  const trimmed = plan.trim();
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1).toLowerCase();
}
