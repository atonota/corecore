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
            // AJA-6228: the "create an account" link of the sign-in screen goes to the trial page (Team B PO decision, AJA-6227).
            // Direct sign-up stays closed (G-79). Empty value: the link uses the realm sign-up page if it is open.
            environmentVariables: [{ name: "IDPASS_TRIAL_URL", default: "" }],
            keycloakVersionTargets: {
                "22-to-25": false,
                "all-other-versions": "keycloak-theme-atonota.jar"
            }
        })
    ]
});
