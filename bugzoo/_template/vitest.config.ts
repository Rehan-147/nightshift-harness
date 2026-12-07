import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["tests/**/*.test.ts", "__nightshift__/**/*.test.ts", "hidden_tests/**/*.test.ts"],
  },
});
