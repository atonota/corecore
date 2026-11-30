import { createRoot } from "react-dom/client";
import { StrictMode } from "react";

// Empty screen shell. Keycloak serves only the built theme files.
createRoot(document.getElementById("root")!).render(<StrictMode />);
