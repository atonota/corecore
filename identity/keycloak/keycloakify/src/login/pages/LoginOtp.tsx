// Screen 4: one-time code (login-otp.ftl).
// One field, not six boxes. The person may type the code with or without spaces.
import type { FormEvent } from "react";
import type { KcContext } from "../KcContext";
import { Box, Field, Layout, SubmitButton, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-otp.ftl" }> };

export default function LoginOtp({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, messagesPerField, message, otpLogin, auth } = kcContext;
    const flow = useFormFlow((form) => ({ otp: value(form, "otp").trim() ? undefined : t("atOtpEmpty") }));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atOtpDoneTitle")}>
                <Box kind="success">{t("atSignInDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const serverError = messagesPerField.existsError("totp", "otp") ? t("atOtpInvalid") : undefined;
    const onSubmit = (event: FormEvent<HTMLFormElement>) => {
        flow.onSubmit(event);
        if (event.defaultPrevented) return;
        // The server reads digits only. Spaces are removed just before sending.
        const input = event.currentTarget.elements.namedItem("otp");
        if (input instanceof HTMLInputElement) input.value = input.value.replace(/\s+/g, "");
    };
    const credentials = otpLogin.userOtpCredentials ?? [];

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atOtpTitle")}>
            <p className="at-lead">{t("atOtpLead")}</p>
            {flow.loading ? <Box kind="info">{t("atOtpLoadingBox")}</Box> : !serverError && message?.type === "error" && <Box kind="error">{message.summary}</Box>}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={onSubmit}>
                {credentials.length > 1 && (
                    <fieldset className="at-choices">
                        <legend className="at-label">{t("atOtpDevice")}</legend>
                        {credentials.map((c) => (
                            <label key={c.id} className="at-check">
                                <input
                                    type="radio"
                                    name="selectedCredentialId"
                                    value={c.id}
                                    defaultChecked={c.id === (otpLogin.selectedCredentialId ?? credentials[0].id)}
                                />
                                <span>{c.userLabel}</span>
                            </label>
                        ))}
                    </fieldset>
                )}
                <Field
                    name="otp"
                    label={t("atOtpLabel")}
                    autoComplete="one-time-code"
                    inputMode="numeric"
                    help={t("atOtpHelp")}
                    code
                    error={flow.errors.otp ?? serverError}
                    inputRef={flow.ref("otp")}
                />
                <SubmitButton loading={flow.loading} label={t("atOtpSubmit")} loadingLabel={t("atOtpLoadingButton")} name="login" />
            </form>
            {auth?.showTryAnotherWayLink && (
                <form className="at-links" action={url.loginAction} method="post">
                    <input type="hidden" name="tryAnotherWay" value="on" />
                    <button type="submit" className="at-link-button">
                        {t("atTryAnotherWay")}
                    </button>
                </form>
            )}
        </Layout>
    );
}
