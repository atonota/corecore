// Screen 3b: new password (login-update-password.ftl).
// The form keeps the hidden user name for password managers (AJA-648).
import type { KcContext } from "../KcContext";
import { AccountField, Box, Checkbox, Layout, PasswordField, SubmitButton, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-update-password.ftl" }> };

export default function UpdatePassword({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, messagesPerField, message } = kcContext;
    // Keycloak gives "username" to required-action screens and "auth.attemptedUsername" to sign-in screens.
    const extra = kcContext as unknown as { username?: unknown };
    const username = typeof extra.username === "string" && extra.username ? extra.username : kcContext.auth?.attemptedUsername;

    const flow = useFormFlow((form) => {
        const password = value(form, "password-new");
        const confirm = value(form, "password-confirm");
        return {
            "password-new": password ? undefined : t("atNewPasswordEmpty"),
            "password-confirm": password && confirm !== password ? t("atNewPasswordMismatch") : undefined
        };
    });

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atUpdateDoneTitle")}>
                <Box kind="success">{t("atUpdateDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atContinue")}
                    </a>
                </div>
            </Layout>
        );
    }

    const serverNew = messagesPerField.existsError("password") ? messagesPerField.get("password") : undefined;
    const serverConfirm = messagesPerField.existsError("password-confirm") ? messagesPerField.get("password-confirm") : undefined;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atUpdateTitle")}>
            <p className="at-lead">{t("atUpdateLead")}</p>
            {flow.loading ? (
                <Box kind="info">{t("atUpdateLoadingBox")}</Box>
            ) : (
                !serverNew && !serverConfirm && message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <AccountField username={username} />
                <PasswordField
                    t={t}
                    name="password-new"
                    label={t("atNewPassword")}
                    autoComplete="new-password"
                    error={flow.errors["password-new"] ?? serverNew}
                    inputRef={flow.ref("password-new")}
                />
                <PasswordField
                    t={t}
                    name="password-confirm"
                    label={t("atNewPasswordConfirm")}
                    autoComplete="new-password"
                    error={flow.errors["password-confirm"] ?? serverConfirm}
                    inputRef={flow.ref("password-confirm")}
                />
                <Checkbox name="logout-sessions" label={t("atLogoutOthers")} defaultChecked />
                <SubmitButton loading={flow.loading} label={t("atUpdateSubmit")} loadingLabel={t("atSavingButton")} />
                {kcContext.isAppInitiatedAction && (
                    <button type="submit" className="at-button" name="cancel-aia" value="true" formNoValidate data-at-no-check="">
                        {t("atCancel")}
                    </button>
                )}
            </form>
        </Layout>
    );
}
