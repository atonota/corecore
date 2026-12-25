// SPDX-License-Identifier: MIT
// Identity provider account link override screen (login-idp-link-confirm-override.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-idp-link-confirm-override.ftl" }> };

export default function LoginIdpLinkConfirmOverride({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, idpDisplayName, message } = kcContext;
    const flow = useFormFlow(() => ({}));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atIdpDoneTitle")}>
                <Box kind="success">{t("atIdpDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atIdpOverrideTitle")}>
            <p className="at-lead">{t("atIdpOverrideLead", { idp: idpDisplayName })}</p>
            {flow.loading ? (
                <Box kind="info">{t("atIdpLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <SubmitButton
                    loading={flow.loading}
                    label={t("atIdpOverrideConfirm", { idp: idpDisplayName })}
                    loadingLabel={t("atSavingButton")}
                    name="submitAction"
                    value="confirmOverride"
                />
            </form>
            <div className="at-links">
                <a className="at-link" href={url.loginRestartFlowUrl}>
                    {t("atBackToLogin")}
                </a>
            </div>
        </Layout>
    );
}
