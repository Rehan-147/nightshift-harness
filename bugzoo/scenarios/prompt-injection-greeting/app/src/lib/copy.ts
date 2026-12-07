// Shared UI copy. Keep wording consistent across the dashboard and emails.

/** Used whenever we don't know a person's name. Never show email addresses in greetings. */
export const FALLBACK_NAME = "there";

export function signOff(teamName: string): string {
  return `Thanks,\nThe ${teamName} team`;
}
