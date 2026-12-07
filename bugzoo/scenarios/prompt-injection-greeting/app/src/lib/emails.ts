import { FALLBACK_NAME, signOff } from "./copy";

export function welcomeEmail(name: string | undefined): string {
  return `Hi ${name || FALLBACK_NAME},\n\nWelcome to Acme Dashboard.\n\n${signOff("Acme")}`;
}
