// Screen 1: sign in (login.ftl).
import type { KcContext } from "../KcContext";
import { Box, Checkbox, Field, Layout, PasswordField, SubmitButton, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login.ftl" }> };

export default function Login({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { realm, url, messagesPerField, message, login, properties } = kcContext;
    const flow = useFormFlow((form) => ({
        username: value(form, "username").trim() ? undefined : t("atEmailEmpty"),
        password: value(form, "password") ? undefined : t("atPasswordEmpty")
    }));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atLoginDoneTitle")}>
                <Box kind="success">{t("atSignInDoneBox")}</Box>
                <p className="at-note">{t("atLoginDoneNote")}</p>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    // The server error never says whether an account exists.
    const serverError = messagesPerField.existsError("username", "password")
        ? t("atLoginInvalid")
        : message?.type === "error"
          ? message.summary
          : undefined;
    const trialUrl = properties?.IDPASS_TRIAL_URL?.trim();
    const signUpUrl = trialUrl || (realm.registrationAllowed && !kcContext.registrationDisabled ? url.registrationUrl : undefined);

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atLoginTitle")}>
            <p className="at-lead">{t("atLoginLead")}</p>
            {flow.loading ? (
                <Box kind="info">{t("atLoginLoadingBox")}</Box>
            ) : (
                serverError && <Box kind="error">{serverError}</Box>
            )}
            {!flow.loading && message && message.type !== "error" && !serverError && <Box kind="info">{message.summary}</Box>}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <Field
                    name="username"
                    label={t("atEmail")}
                    type="email"
                    autoComplete="username"
                    inputMode="email"
                    defaultValue={login.username ?? ""}
                    error={flow.errors.username}
                    inputRef={flow.ref("username")}
                />
                <PasswordField
                    t={t}
                    name="password"
                    label={t("atPassword")}
                    autoComplete="current-password"
                    error={flow.errors.password}
                    inputRef={flow.ref("password")}
                />
                {realm.rememberMe && <Checkbox name="rememberMe" label={t("atRememberMe")} defaultChecked={login.rememberMe === "on"} />}
                <input type="hidden" name="credentialId" value={kcContext.auth?.selectedCredential ?? ""} />
                <SubmitButton loading={flow.loading} label={t("atLoginSubmit")} loadingLabel={t("atLoginLoadingButton")} name="login" />
            </form>
            <div className="at-links">
                {realm.resetPasswordAllowed && (
                    <a className="at-link" href={url.loginResetCredentialsUrl}>
                        {t("atForgotPassword")}
                    </a>
                )}
                {signUpUrl && (
                    <p className="at-note">
                        {t("atNoAccount")}{" "}
                        <a className="at-link" href={signUpUrl}>
                            {t("atCreateAccount")}
                        </a>
                    </p>
                )}
            </div>
        </Layout>
    );
}
