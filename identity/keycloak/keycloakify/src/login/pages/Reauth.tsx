// Screen 6: repeat sign-in before a sensitive action (login.ftl or login-password.ftl with a known user).
// The person cannot skip this step on screen. The server decides when it is needed.
import type { KcContext } from "../KcContext";
import type { MessageKey } from "../messages";
import { readSensitiveAction, type SensitiveAction } from "../reauth";
import { AccountField, Box, Layout, PasswordField, SubmitButton, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login.ftl" | "login-password.ftl" }> };

const LEAD: Record<SensitiveAction, MessageKey> = {
    password: "atReauthLeadPassword",
    twoFactor: "atReauthLeadTwoFactor",
    email: "atReauthLeadEmail",
    generic: "atReauthLeadGeneric"
};
const DONE_BOX: Record<SensitiveAction, MessageKey> = {
    password: "atReauthDoneBoxPassword",
    twoFactor: "atReauthDoneBoxTwoFactor",
    email: "atReauthDoneBoxEmail",
    generic: "atReauthDoneBoxGeneric"
};
const DONE_BUTTON: Record<SensitiveAction, MessageKey> = {
    password: "atReauthDoneButtonPassword",
    twoFactor: "atContinue",
    email: "atReauthDoneButtonEmail",
    generic: "atContinue"
};

export default function Reauth({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, messagesPerField, message, realm } = kcContext;
    const { action, back } = readSensitiveAction();
    const username = kcContext.auth?.attemptedUsername ?? (kcContext.pageId === "login.ftl" ? kcContext.login.username : undefined);
    const flow = useFormFlow((form) => ({ password: value(form, "password") ? undefined : t("atPasswordEmpty") }));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atReauthDoneTitle")}>
                <Box kind="success">{t(DONE_BOX[action])}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t(DONE_BUTTON[action])}
                    </a>
                </div>
            </Layout>
        );
    }

    const serverError = messagesPerField.existsError("password", "username") ? t("atReauthInvalid") : undefined;
    const otherError = !serverError && message?.type === "error" ? message.summary : undefined;
    const cancel = () => {
        if (back) window.location.assign(back);
        else window.history.back();
    };

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atReauthTitle")}>
            <p className="at-lead">{t(LEAD[action])}</p>
            {username && <p className="at-account">{t("atReauthAccount", { email: username })}</p>}
            {flow.loading ? <Box kind="info">{t("atReauthLoadingBox")}</Box> : otherError && <Box kind="error">{otherError}</Box>}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <AccountField username={username} />
                <PasswordField
                    t={t}
                    name="password"
                    label={t("atPassword")}
                    autoComplete="current-password"
                    error={flow.errors.password ?? serverError}
                    inputRef={flow.ref("password")}
                />
                <div className="at-actions">
                    <SubmitButton loading={flow.loading} label={t("atContinue")} loadingLabel={t("atReauthLoadingButton")} name="login" />
                    <button type="button" className="at-button" onClick={cancel}>
                        {t("atCancel")}
                    </button>
                </div>
            </form>
            {realm.resetPasswordAllowed && (
                <div className="at-links">
                    <a className="at-link" href={url.loginResetCredentialsUrl}>
                        {t("atForgotPassword")}
                    </a>
                </div>
            )}
        </Layout>
    );
}
