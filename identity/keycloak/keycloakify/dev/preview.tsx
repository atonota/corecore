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
const serverErr = state === "error" ? { message: { type: "error", summary: "İşlem tamamlanamadı. Yeniden deneyin." } } : {};
const longEmail = "uzun.bir.e-posta.adresi-ornegi.icin@example.com";
const SERVER_ERROR_SCREENS = new Set([
    "grant",
    "reset-otp",
    "select-authenticator",
    "webauthn-authenticate",
    "webauthn-error",
    "passkey-login",
    "idp-link-confirm",
    "idp-link-override",
    "idp-link-email",
    "link-idp-action",
    "terms",
    "select-organization"
]);
const WEBAUTHN_SCREENS = new Set(["webauthn-authenticate", "webauthn-register", "passkey-login"]);

if (state === "loading" && WEBAUTHN_SCREENS.has(screen)) {
    const pending = () => new Promise<null>(() => {});
    Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true });
    Object.defineProperty(window.navigator, "credentials", {
        value: { get: pending, create: pending },
        configurable: true
    });
}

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
        case "totp-setup":
            return mock("login-config-totp.ftl", { isAppInitiatedAction: true, ...success }, lang);
        case "reset-otp":
            return mock("login-reset-otp.ftl", { ...serverErr, ...success }, lang);
        case "recovery-codes-config":
            return mock(
                "login-recovery-authn-code-config.ftl",
                {
                    isAppInitiatedAction: true,
                    recoveryAuthnCodesConfigBean: {
                        generatedRecoveryAuthnCodesList: [
                            "123456789012",
                            "234567890123",
                            "345678901234",
                            "456789012345",
                            "567890123456",
                            "678901234567",
                            "789012345678",
                            "890123456789"
                        ],
                        generatedRecoveryAuthnCodesAsString:
                            "123456789012,234567890123,345678901234,456789012345,567890123456,678901234567,789012345678,890123456789",
                        generatedAt: 1764672000000
                    },
                    ...success
                },
                lang
            );
        case "recovery-code-input":
            return mock(
                "login-recovery-authn-code-input.ftl",
                { recoveryAuthnCodesInputBean: { codeNumber: 1 }, auth: { showTryAnotherWayLink: true }, ...success },
                lang
            );
        case "select-authenticator":
            return mock("select-authenticator.ftl", { ...serverErr, ...success }, lang);
        case "webauthn-authenticate":
            return mock(
                "webauthn-authenticate.ftl",
                {
                    challenge: "YWJjZA",
                    shouldDisplayAuthenticators: true,
                    authenticators: {
                        authenticators: [
                            {
                                credentialId: "Y3JlZC0x",
                                label: "Dizüstü bilgisayar",
                                createdAt: "2026-12-01",
                                transports: { iconClass: "kcWebAuthnDefaultIcon" }
                            }
                        ]
                    },
                    auth: { showTryAnotherWayLink: true },
                    ...serverErr,
                    ...success
                },
                lang
            );
        case "webauthn-register":
            return mock("webauthn-register.ftl", { challenge: "YWJjZA", userid: "dXNlcg", ...success }, lang);
        case "webauthn-error":
            return mock("webauthn-error.ftl", { isAppInitiatedAction: true, ...serverErr, ...success }, lang);
        case "passkey-login":
            return mock("login-passkeys-conditional-authenticate.ftl", { challenge: "YWJjZA", ...serverErr, ...success }, lang);
        case "idp-link-confirm":
            return mock("login-idp-link-confirm.ftl", { idpAlias: "Kurumsal Kimlik", ...serverErr, ...success }, lang);
        case "idp-link-override":
            return mock("login-idp-link-confirm-override.ftl", { idpDisplayName: "Kurumsal Kimlik", ...serverErr, ...success }, lang);
        case "idp-link-email":
            return mock(
                "login-idp-link-email.ftl",
                {
                    idpAlias: "Kurumsal Kimlik",
                    brokerContext: { username: longEmail },
                    ...(state === "loading" ? { message: { type: "info", summary: "Doğrulama e-postası gönderildi." } } : {}),
                    ...serverErr,
                    ...success
                },
                lang
            );
        case "idp-review-profile":
            return mock("idp-review-user-profile.ftl", success, lang);
        case "link-idp-action":
            return mock("link-idp-action.ftl", { idpDisplayName: "Kurumsal Kimlik", ...serverErr, ...success }, lang);
        case "terms":
            return mock("terms.ftl", { ...serverErr, ...success }, lang);
        case "update-profile":
            return mock("login-update-profile.ftl", { isAppInitiatedAction: true, ...success }, lang);
        case "select-organization":
            return mock("select-organization.ftl", { ...serverErr, ...success }, lang);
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
    "totp-setup": { totp: "482 913", userLabel: "Telefon" },
    "recovery-code-input": { recoveryCodeInput: "1234-5678-9012" },
    "webauthn-register": { authenticatorLabel: "Geçiş anahtarım" },
    "idp-review-profile": { firstName: "Deniz", lastName: "Kaya", email: longEmail },
    "update-profile": { firstName: "Deniz", lastName: "Kaya", email: longEmail },
    grant: {},
    reauth: { password: "uzun-bir-parola" }
};

// The preview never leaves the page. React handles the submit first, then this stops the browser.
window.addEventListener("submit", (event) => event.preventDefault());

flushSync(() => createRoot(document.getElementById("root")!).render(<KcPage kcContext={context()} />));

const form = document.querySelector("form");
if (form && (state === "loading" || (state === "error" && !SERVER_ERROR_SCREENS.has(screen)))) {
    if (state === "error" && screen === "webauthn-register") {
        const labelInput = form.elements.namedItem("authenticatorLabel");
        if (labelInput instanceof HTMLInputElement) labelInput.value = "";
    }
    if (state === "loading") {
        for (const [name, v] of Object.entries(FILL[screen] ?? {})) {
            const input = form.elements.namedItem(name);
            if (input instanceof HTMLInputElement) input.value = v;
        }
        if (screen === "recovery-codes-config") {
            const confirmBox = form.elements.namedItem("recoveryCodesConfirmed");
            if (confirmBox instanceof HTMLInputElement) confirmBox.checked = true;
        }
    }
    flushSync(() => form.requestSubmit());
}
