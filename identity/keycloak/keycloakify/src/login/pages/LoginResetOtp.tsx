// SPDX-License-Identifier: MIT
// OTP device reset selection screen (login-reset-otp.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-reset-otp.ftl" }> };

export default function LoginResetOtp({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, messagesPerField, message, configuredOtpCredentials } = kcContext;
    const flow = useFormFlow(() => ({}));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atResetOtpDoneTitle")}>
                <Box kind="success">{t("atResetOtpDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const credentials = configuredOtpCredentials.userOtpCredentials ?? [];
    const activeId = configuredOtpCredentials.selectedCredentialId || credentials[0]?.id;
    const serverError = messagesPerField.existsError("totp")
        ? messagesPerField.get("totp")
        : message?.type === "error"
          ? message.summary
          : undefined;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atResetOtpTitle")}>
            <p className="at-lead">{t("atResetOtpLead")}</p>
            {flow.loading ? <Box kind="info">{t("atSelectionLoadingBox")}</Box> : serverError && <Box kind="error">{serverError}</Box>}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                {credentials.length > 0 && (
                    <fieldset className="at-choices">
                        <legend className="at-label">{t("atOtpDevice")}</legend>
                        {credentials.map((credential) => (
                            <label key={credential.id} className="at-check">
                                <input
                                    type="radio"
                                    name="selectedCredentialId"
                                    value={credential.id}
                                    defaultChecked={credential.id === activeId}
                                />
                                <span>{credential.userLabel}</span>
                            </label>
                        ))}
                    </fieldset>
                )}
                <SubmitButton loading={flow.loading} label={t("atContinue")} loadingLabel={t("atSavingButton")} />
            </form>
        </Layout>
    );
}
