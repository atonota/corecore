// Re-authentication before a sensitive action (project owner decision, Wednesday 2 December 2026).
// Sensitive actions: change password, turn off two-step verification, change email.
// The app asks the server with kc_action and prompt=login or max_age=0. The server shows the sign-in form
// with the user already known. This file only names the action on screen. The server enforces the step.
import type { KcContext } from "./KcContext";

export type SensitiveAction = "password" | "twoFactor" | "email" | "generic";

const STORE = "at-reauth";

/** The action named in kc_action. */
function actionOf(kcAction: string): SensitiveAction {
    const name = kcAction.split(":")[0].toUpperCase();
    if (name === "UPDATE_PASSWORD") return "password";
    if (name === "DELETE_CREDENTIAL") return "twoFactor";
    if (name === "UPDATE_EMAIL") return "email";
    return "generic";
}

type Stored = { action: SensitiveAction; back?: string };

/**
 * The first request carries kc_action and redirect_uri. Later pages of the same tab (for example after a wrong
 * password) do not, so the values stay in sessionStorage. A new sign-in request without kc_action clears them.
 */
export function readSensitiveAction(): Stored {
    const params = new URLSearchParams(window.location.search);
    const kcAction = params.get("kc_action");
    try {
        if (kcAction) {
            const stored: Stored = { action: actionOf(kcAction), back: params.get("redirect_uri") ?? undefined };
            window.sessionStorage.setItem(STORE, JSON.stringify(stored));
            return stored;
        }
        if (params.has("client_id")) {
            window.sessionStorage.removeItem(STORE);
            return { action: "generic" };
        }
        const raw = window.sessionStorage.getItem(STORE);
        return raw ? (JSON.parse(raw) as Stored) : { action: "generic" };
    } catch {
        return { action: kcAction ? actionOf(kcAction) : "generic" };
    }
}

/** The server shows the sign-in form for a known user: this is a repeat sign-in. */
export function isReauthentication(kcContext: KcContext): boolean {
    if (kcContext.pageId === "login-password.ftl") return true;
    if (kcContext.pageId !== "login.ftl") return false;
    return Boolean(kcContext.usernameHidden || (kcContext.auth?.showUsername && kcContext.auth.attemptedUsername));
}
