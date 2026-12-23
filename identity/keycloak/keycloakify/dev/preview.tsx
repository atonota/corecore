// AJA-6228: local preview of every screen and state with mock contexts. Not part of the theme archive.
// Address: /dev/preview.html?screen=login&state=error&lang=tr
import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import KcPage from "../src/login/KcPage";
import { fieldErrors, mock } from "./mock";

const params = new URLSearchParams(window.location.search);
const screen = params.get("screen") ?? "login";
const state = params.get("state") ?? "empty";
const lang = params.get("lang") ?? "tr";

const success = state === "success" ? { message: { type: "success", summary: "ok" } } : {};
const longEmail = "uzun.bir.e-posta.adresi-ornegi.icin@example.com";
const grant = {
    oauth: {
        client: "Muhasebe ve Bordro",
        code: "c",
        clientScopesRequested: [
            { consentScreenText: "${profileScopeConsentText}" },
            { consentScreenText: "${emailScopeConsentText}" },
            { consentScreenText: "${organizationScopeConsentText}" }
        ]
    },
    client: { clientId: "muhasebe", name: "Muhasebe ve Bordro", attributes: {} }
};

function context() {
    switch (screen) {
        case "register":
            return mock("register.ftl", { passwordPolicies: { length: 12 }, ...success }, lang);
        case "reset":
            return mock("login-reset-password.ftl", success, lang);
        case "update-password":
            return mock("login-update-password.ftl", { auth: { attemptedUsername: longEmail }, ...success }, lang);
        case "otp":
            return mock("login-otp.ftl", { ...success, auth: { showTryAnotherWayLink: true } }, lang);
        case "grant":
            return mock(
                "login-oauth-grant.ftl",
                { ...grant, ...success, ...(state === "error" ? { message: { type: "error", summary: "x" } } : {}) },
                lang
            );
        // AJA-4508: basic pages of decision note 0021, P4. Long texts on purpose: the page must not overflow at 320 px.
        case "verify-email":
            return mock(
                "login-verify-email.ftl",
                { user: { email: longEmail }, message: { type: "warning", summary: lang === "en" ? "Verify your email address to use your account." : "Hesabınızı kullanmak için e-posta adresinizi doğrulayın." } },
                lang
            );
        case "page-expired":
            return mock("login-page-expired.ftl", {}, lang);
        case "logout":
            return mock(
                "logout-confirm.ftl",
                { logoutConfirm: { code: "c", skipLink: false }, client: { baseUrl: "#uygulama" }, realm: { name: "platform" } },
                lang
            );
        case "error":
            return mock(
                "error.ftl",
                { message: { type: "error", summary: "Bu bağlantı çalışmıyor. Uygulamaya dönüp yeniden deneyin." }, client: { baseUrl: "#uygulama" }, skipLink: false },
                lang
            );
        case "info":
            return mock(
                "info.ftl",
                {
                    messageHeader: undefined,
                    message: { type: "info", summary: "Şu işlemleri yapın:" },
                    requiredActions: ["VERIFY_EMAIL", "UPDATE_PASSWORD", "CONFIGURE_TOTP"],
                    skipLink: false,
                    pageRedirectUri: undefined,
                    actionUri: "#devam"
                },
                lang
            );
        case "reauth":
            if (!params.has("kc_action")) window.history.replaceState(null, "", `${window.location.pathname}?${params}&kc_action=UPDATE_PASSWORD`);
            return mock(
                "login.ftl",
                {
                    auth: { showUsername: true, attemptedUsername: longEmail },
                    usernameHidden: true,
                    login: { username: longEmail },
                    ...success
                },
                lang
            );
        default:
            return mock(
                "login.ftl",
                {
                    realm: { rememberMe: true },
                    properties: { IDPASS_TRIAL_URL: "#deneme" },
                    ...success,
                    ...(params.get("server") === "error"
                        ? { messagesPerField: fieldErrors({ username: "x" }), message: { type: "error", summary: "x" } }
                        : {})
                },
                lang
            );
    }
}

const FILL: Record<string, Record<string, string>> = {
    login: { username: longEmail, password: "uzun-bir-parola" },
    register: { firstName: "Deniz", lastName: "Kaya", email: longEmail, password: "uzun-bir-parola", "password-confirm": "uzun-bir-parola" },
    reset: { username: longEmail },
    "update-password": { "password-new": "uzun-bir-parola", "password-confirm": "uzun-bir-parola" },
    otp: { otp: "482 913" },
    grant: {},
    reauth: { password: "uzun-bir-parola" }
};

// The preview never leaves the page. React handles the submit first, then this stops the browser.
window.addEventListener("submit", (event) => event.preventDefault());

flushSync(() => createRoot(document.getElementById("root")!).render(<KcPage kcContext={context()} />));

const form = document.querySelector("form");
if (form && (state === "loading" || (state === "error" && screen !== "grant"))) {
    if (state === "loading") {
        for (const [name, v] of Object.entries(FILL[screen] ?? {})) {
            const input = form.elements.namedItem(name);
            if (input instanceof HTMLInputElement) input.value = v;
        }
    }
    flushSync(() => form.requestSubmit());
}
