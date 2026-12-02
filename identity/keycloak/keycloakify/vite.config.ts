import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { keycloakify } from "keycloakify/vite-plugin";

// Decision note D-17 (frappesetup, 0021-keycloakify-login-screens.md): build only the "all-other-versions" archive, for Keycloak 26.
// The account "Multi-Page" option stays off. It needs a Java extension, which breaks G-152.
export default defineConfig({
    plugins: [
        react(),
        keycloakify({
            themeName: "atonota",
            accountThemeImplementation: "none",
            keycloakVersionTargets: {
                "22-to-25": false,
                "all-other-versions": "keycloak-theme-atonota.jar"
            }
        })
    ]
});
