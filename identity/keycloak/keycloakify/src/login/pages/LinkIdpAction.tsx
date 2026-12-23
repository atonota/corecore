// SPDX-License-Identifier: MIT
// App-initiated identity provider linking action screen (link-idp-action.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "link-idp-action.ftl" }> };

export default function LinkIdpAction({ kcContext }: Props) {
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
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atLinkIdpActionTitle", { idp: idpDisplayName })}>
            <p className="at-lead">{t("atLinkIdpActionLead", { idp: idpDisplayName })}</p>
            {flow.loading ? (
                <Box kind="info">{t("atIdpLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <div className="at-actions" data-even="">
                    <SubmitButton
                        loading={flow.loading}
                        label={t("atContinue")}
                        loadingLabel={t("atSavingButton")}
                        name="continue"
                        value="true"
                    />
                    <button type="submit" className="at-button" name="cancel-aia" value="true" data-at-no-check="">
                        {t("atCancel")}
                    </button>
                </div>
            </form>
        </Layout>
    );
}
