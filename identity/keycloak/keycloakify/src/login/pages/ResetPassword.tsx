// Screen 3a: forgot password (login-reset-password.ftl).
// The success text never says whether the address is registered.
import type { KcContext } from "../KcContext";
import { Box, Field, Layout, SubmitButton, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-reset-password.ftl" }> };

export default function ResetPassword({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, messagesPerField, message, auth } = kcContext;
    const flow = useFormFlow((form) => ({ username: value(form, "username").trim() ? undefined : t("atEmailEmpty") }));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atResetDoneTitle")}>
                <Box kind="success">{t("atResetDoneBox")}</Box>
                <p className="at-note">{t("atResetDoneNote")}</p>
                <div className="at-links">
                    <a className="at-link" href={url.loginUrl}>
                        {t("atBackToLogin")}
                    </a>
                </div>
            </Layout>
        );
    }

    const serverError = messagesPerField.existsError("username") ? messagesPerField.get("username") : undefined;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atResetTitle")}>
            <p className="at-lead">{t("atResetLead")}</p>
            {flow.loading ? <Box kind="info">{t("atResetLoadingBox")}</Box> : !serverError && message?.type === "error" && <Box kind="error">{message.summary}</Box>}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <Field
                    name="username"
                    label={t("atEmail")}
                    type="email"
                    inputMode="email"
                    autoComplete="username"
                    defaultValue={auth?.attemptedUsername ?? ""}
                    error={flow.errors.username ?? serverError}
                    inputRef={flow.ref("username")}
                />
                <SubmitButton loading={flow.loading} label={t("atResetSubmit")} loadingLabel={t("atResetLoadingButton")} />
            </form>
            <div className="at-links">
                <a className="at-link" href={url.loginUrl}>
                    {t("atBackToLogin")}
                </a>
            </div>
        </Layout>
    );
}
