import type { ReactNode } from "react";
import type { KcContext } from "./KcContext";
import { isReauthentication } from "./reauth";
import ErrorPage from "./pages/Error";
import Info from "./pages/Info";
import IdpReviewUserProfile from "./pages/IdpReviewUserProfile";
import LinkIdpAction from "./pages/LinkIdpAction";
import Login from "./pages/Login";
import LoginConfigTotp from "./pages/LoginConfigTotp";
import LoginIdpLinkConfirm from "./pages/LoginIdpLinkConfirm";
import LoginIdpLinkConfirmOverride from "./pages/LoginIdpLinkConfirmOverride";
import LoginIdpLinkEmail from "./pages/LoginIdpLinkEmail";
import LoginOauthGrant from "./pages/LoginOauthGrant";
import LoginOtp from "./pages/LoginOtp";
import LoginPageExpired from "./pages/LoginPageExpired";
import LoginVerifyEmail from "./pages/LoginVerifyEmail";
import LogoutConfirm from "./pages/LogoutConfirm";
import LoginPasskeysConditionalAuthenticate from "./pages/LoginPasskeysConditionalAuthenticate";
import LoginRecoveryAuthnCodeConfig from "./pages/LoginRecoveryAuthnCodeConfig";
import LoginRecoveryAuthnCodeInput from "./pages/LoginRecoveryAuthnCodeInput";
import LoginResetOtp from "./pages/LoginResetOtp";
import LoginUpdateProfile from "./pages/LoginUpdateProfile";
import Reauth from "./pages/Reauth";
import Register from "./pages/Register";
import ResetPassword from "./pages/ResetPassword";
import SelectAuthenticator from "./pages/SelectAuthenticator";
import SelectOrganization from "./pages/SelectOrganization";
import Terms from "./pages/Terms";
import UpdatePassword from "./pages/UpdatePassword";
import WebauthnAuthenticate from "./pages/WebauthnAuthenticate";
import WebauthnError from "./pages/WebauthnError";
import WebauthnRegister from "./pages/WebauthnRegister";

// Sign-in screens of the identity product (G-80, AJA-6228) and second-step screens of decision note 0021, P5 (AJA-4509).
// Other pages come in the remaining parts of decision note 0021 (P4 and P6). Until then they render nothing,
// as in the skeleton. The current FTL theme stays the live theme until the switch (P8).
export default function KcPage({ kcContext }: { kcContext: KcContext }): ReactNode {
    if (isReauthentication(kcContext)) {
        return <Reauth kcContext={kcContext as Extract<KcContext, { pageId: "login.ftl" | "login-password.ftl" }>} />;
    }
    switch (kcContext.pageId) {
        case "login.ftl":
            return <Login kcContext={kcContext} />;
        case "register.ftl":
            return <Register kcContext={kcContext} />;
        case "login-reset-password.ftl":
            return <ResetPassword kcContext={kcContext} />;
        case "login-update-password.ftl":
            return <UpdatePassword kcContext={kcContext} />;
        case "login-otp.ftl":
            return <LoginOtp kcContext={kcContext} />;
        case "login-config-totp.ftl":
            return <LoginConfigTotp kcContext={kcContext} />;
        case "login-reset-otp.ftl":
            return <LoginResetOtp kcContext={kcContext} />;
        case "login-recovery-authn-code-config.ftl":
            return <LoginRecoveryAuthnCodeConfig kcContext={kcContext} />;
        case "login-recovery-authn-code-input.ftl":
            return <LoginRecoveryAuthnCodeInput kcContext={kcContext} />;
        case "select-authenticator.ftl":
            return <SelectAuthenticator kcContext={kcContext} />;
        case "webauthn-authenticate.ftl":
            return <WebauthnAuthenticate kcContext={kcContext} />;
        case "webauthn-register.ftl":
            return <WebauthnRegister kcContext={kcContext} />;
        case "webauthn-error.ftl":
            return <WebauthnError kcContext={kcContext} />;
        case "login-passkeys-conditional-authenticate.ftl":
            return <LoginPasskeysConditionalAuthenticate kcContext={kcContext} />;
        case "login-idp-link-confirm.ftl":
            return <LoginIdpLinkConfirm kcContext={kcContext} />;
        case "login-idp-link-confirm-override.ftl":
            return <LoginIdpLinkConfirmOverride kcContext={kcContext} />;
        case "login-idp-link-email.ftl":
            return <LoginIdpLinkEmail kcContext={kcContext} />;
        case "idp-review-user-profile.ftl":
            return <IdpReviewUserProfile kcContext={kcContext} />;
        case "link-idp-action.ftl":
            return <LinkIdpAction kcContext={kcContext} />;
        case "terms.ftl":
            return <Terms kcContext={kcContext} />;
        case "login-update-profile.ftl":
            return <LoginUpdateProfile kcContext={kcContext} />;
        case "select-organization.ftl":
            return <SelectOrganization kcContext={kcContext} />;
        case "login-oauth-grant.ftl":
            return <LoginOauthGrant kcContext={kcContext} />;
        case "login-verify-email.ftl":
            return <LoginVerifyEmail kcContext={kcContext} />;
        case "login-page-expired.ftl":
            return <LoginPageExpired kcContext={kcContext} />;
        case "logout-confirm.ftl":
            return <LogoutConfirm kcContext={kcContext} />;
        case "error.ftl":
            return <ErrorPage kcContext={kcContext} />;
        case "info.ftl":
            return <Info kcContext={kcContext} />;
        default:
            return null;
    }
}
