import { createRoot } from "react-dom/client";
import { StrictMode } from "react";
import { KcPage } from "./kc.gen";

// Keycloak sets window.kcContext on its own pages. Without it the shell stays empty.
createRoot(document.getElementById("root")!).render(
    <StrictMode>{window.kcContext ? <KcPage kcContext={window.kcContext} /> : null}</StrictMode>
);
