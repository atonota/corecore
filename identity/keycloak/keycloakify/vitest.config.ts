import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Screen tests run in jsdom. The keycloakify plugin is not loaded here: it only builds the theme archive.
export default defineConfig({
    plugins: [react()],
    test: {
        environment: "jsdom",
        include: ["tests/ui/**/*.test.tsx"],
        restoreMocks: true
    }
});
