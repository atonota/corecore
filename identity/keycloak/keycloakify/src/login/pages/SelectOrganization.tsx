// SPDX-License-Identifier: MIT
// Organization selection screen (select-organization.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "select-organization.ftl" }> };

export default function SelectOrganization({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, user, message } = kcContext;
    const flow = useFormFlow(() => ({}));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atOrgDoneTitle")}>
                <Box kind="success">{t("atSignInDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const organizations = user.organizations ?? [];

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atOrgTitle")}>
            <p className="at-lead">{t("atOrgLead")}</p>
            {flow.loading ? (
                <Box kind="info">{t("atSelectionLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <ul className="at-choice-list">
                    {organizations.map((organization) => (
                        <li key={organization.alias}>
                            <button
                                type="submit"
                                className="at-choice"
                                name="kc.org"
                                value={organization.alias}
                                aria-disabled={flow.loading || undefined}
                            >
                                <span className="at-choice-title">{organization.name?.trim() || organization.alias}</span>
                            </button>
                        </li>
                    ))}
                </ul>
            </form>
        </Layout>
    );
}
