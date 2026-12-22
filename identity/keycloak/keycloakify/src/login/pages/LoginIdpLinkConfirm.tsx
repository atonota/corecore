// SPDX-License-Identifier: MIT
// Identity provider account link confirmation screen (login-idp-link-confirm.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-idp-link-confirm.ftl" }> };

export default function LoginIdpLinkConfirm({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, idpAlias, message } = kcContext;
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
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atIdpConfirmTitle")}>
            <p className="at-lead">{t("atIdpConfirmLead", { idp: idpAlias })}</p>
            {flow.loading ? (
                <Box kind="info">{t("atIdpLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <div className="at-actions">
                    <SubmitButton
                        loading={flow.loading}
                        label={t("atIdpLinkAccount", { idp: idpAlias })}
                        loadingLabel={t("atSavingButton")}
                        name="submitAction"
                        value="linkAccount"
                    />
                    <button
                        type="submit"
                        className="at-button"
                        name="submitAction"
                        value="updateProfile"
                        aria-disabled={flow.loading || undefined}
                    >
                        {t("atIdpReviewProfile")}
                    </button>
                </div>
            </form>
        </Layout>
    );
}
