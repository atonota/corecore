import { createRoot } from "react-dom/client";
import { StrictMode } from "react";

// Boş ekran kabuğu. Keycloak yalnız derlenmiş tema dosyalarını sunar.
createRoot(document.getElementById("root")!).render(<StrictMode />);
