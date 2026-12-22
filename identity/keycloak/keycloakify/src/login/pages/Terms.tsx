// SPDX-License-Identifier: MIT
// Terms and conditions acceptance screen (terms.ftl, AJA-4509).
// Renders realm terms as plain text paragraphs only (GV-2: never dangerouslySetInnerHTML).
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "terms.ftl" }> };

function resolveTermsParagraphs(kcContext: Props["kcContext"], fallback: string): string[] {
    const custom = (kcContext.__localizationRealmOverridesTermsText ?? "").trim();
    const chosen = custom && !/^\$\{.+\}$/.test(custom) && !/keycloak|patternfly/i.test(custom) ? custom : fallback;
    return chosen
        .split(/\n{2,}/)
        .map((chunk) => chunk.trim())
        .filter(Boolean);
}

export default function Terms({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, message } = kcContext;
    const flow = useFormFlow(() => ({}));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atTermsDoneTitle")}>
                <Box kind="success">{t("atTermsDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const paragraphs = resolveTermsParagraphs(kcContext, t("atTermsBody"));

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atTermsTitle")}>
            <p className="at-lead">{t("atTermsLead")}</p>
            <div className="at-terms">
                {paragraphs.map((paragraph, idx) => (
                    <p key={idx}>{paragraph}</p>
                ))}
            </div>
            {flow.loading ? (
                <Box kind="info">{t("atTermsLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <div className="at-actions" data-even="">
                    <SubmitButton
                        loading={flow.loading}
                        label={t("atTermsAccept")}
                        loadingLabel={t("atSavingButton")}
                        name="accept"
                        value="yes"
                    />
                    <button type="submit" className="at-button" name="cancel" value="no" data-at-no-check="">
                        {t("atCancel")}
                    </button>
                </div>
            </form>
        </Layout>
    );
}
