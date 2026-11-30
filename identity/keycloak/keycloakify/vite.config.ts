import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { keycloakify } from "keycloakify/vite-plugin";

// Karar notu 0021: yalnız Keycloak 26 için "all-other-versions" arşivi üretilir.
// Hesap sayfasının "Multi-Page" seçeneği kapalıdır: Java eklentisi ister, G-152'yi bozar.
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
