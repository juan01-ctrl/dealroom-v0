import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "tests",
  testMatch: "**/*.spec.ts",
  use: {
    baseURL: "http://127.0.0.1:4174",
    screenshot: "only-on-failure",
    // New replies are revealed a few characters a frame, with a hidden full copy for screen
    // readers; a text query matched both mid-reveal. Reduced motion shows each reply whole.
    reducedMotion: "reduce",
    launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE },
  },
});
