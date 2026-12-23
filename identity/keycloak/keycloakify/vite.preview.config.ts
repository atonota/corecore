import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Local preview of the screens with mock contexts. Not part of the theme archive.
export default defineConfig({ plugins: [react()] });
