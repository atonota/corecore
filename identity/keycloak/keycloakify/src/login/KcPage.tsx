import type { ReactNode } from "react";
import type { KcContext } from "./KcContext";
import { isReauthentication } from "./reauth";
import ErrorPage from "./pages/Error";
import Info from "./pages/Info";
import Login from "./pages/Login";
import LoginOauthGrant from "./pages/LoginOauthGrant";
import LoginOtp from "./pages/LoginOtp";
import LoginPageExpired from "./pages/LoginPageExpired";
import LoginVerifyEmail from "./pages/LoginVerifyEmail";
import LogoutConfirm from "./pages/LogoutConfirm";
import Reauth from "./pages/Reauth";
import Register from "./pages/Register";
import ResetPassword from "./pages/ResetPassword";
import UpdatePassword from "./pages/UpdatePassword";

// Sign-in screens of the identity product (G-80, AJA-6228). Design: AJA-6227.
// Basic pages of decision note 0021, P4 (AJA-4508): email verification, expired page, sign-out, error and information.
// Other pages come in the next parts (P5 and P6). Until then they render nothing, as in the skeleton. The current FTL theme stays the live theme until the switch (P8).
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
