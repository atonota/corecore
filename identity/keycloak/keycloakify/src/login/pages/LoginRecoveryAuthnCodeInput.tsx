// SPDX-License-Identifier: MIT
// Recovery authentication code sign-in screen (login-recovery-authn-code-input.ftl, AJA-4509).
import type { FormEvent } from "react";
import type { KcContext } from "../KcContext";
import { Box, Field, Layout, SubmitButton, TryAnotherWay, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-recovery-authn-code-input.ftl" }> };

export default function LoginRecoveryAuthnCodeInput({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, messagesPerField, message, recoveryAuthnCodesInputBean, auth } = kcContext;
    const codeNumber = recoveryAuthnCodesInputBean.codeNumber;

    const flow = useFormFlow((form) => ({
        recoveryCodeInput: value(form, "recoveryCodeInput").trim() ? undefined : t("atRecoveryInputEmpty")
    }));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atRecoveryInputDoneTitle")}>
                <Box kind="success">{t("atSignInDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const serverError = messagesPerField.existsError("recoveryCodeInput") ? t("atRecoveryInputInvalid") : undefined;

    const onSubmit = (event: FormEvent<HTMLFormElement>) => {
        flow.onSubmit(event);
        if (event.defaultPrevented) return;
        const codeField = event.currentTarget.elements.namedItem("recoveryCodeInput");
        if (codeField instanceof HTMLInputElement) {
            codeField.value = codeField.value.replace(/[\s-]+/g, "");
        }
    };

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atRecoveryInputTitle")}>
            <p className="at-lead">{t("atRecoveryInputLead", { n: codeNumber })}</p>
            {flow.loading ? (
                <Box kind="info">{t("atRecoveryInputLoadingBox")}</Box>
            ) : (
                !serverError && message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={onSubmit}>
                <Field
                    name="recoveryCodeInput"
                    label={t("atRecoveryInputLabel", { n: codeNumber })}
                    autoComplete="off"
                    help={t("atRecoveryInputHelp")}
                    code
                    error={flow.errors.recoveryCodeInput ?? serverError}
                    inputRef={flow.ref("recoveryCodeInput")}
                />
                <SubmitButton loading={flow.loading} label={t("atOtpSubmit")} loadingLabel={t("atOtpLoadingButton")} name="login" />
            </form>
            <TryAnotherWay show={auth?.showTryAnotherWayLink} action={url.loginAction} t={t} />
        </Layout>
    );
}
