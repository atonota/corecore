// SPDX-License-Identifier: MIT
// Screen 8: the page has expired (login-page-expired.ftl). AJA-4508, decision note 0021 P4.
// Both choices are full action sentences, as in the current theme.
import type { KcContext } from "../KcContext";
import { Layout, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-page-expired.ftl" }> };

export default function LoginPageExpired({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url } = kcContext;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atExpiredTitle")}>
            <p className="at-lead">{t("atExpiredLead")}</p>
            <div className="at-actions">
                <a className="at-button" data-primary="" href={url.loginRestartFlowUrl}>
                    {t("atExpiredRestart")}
                </a>
                <a className="at-button" href={url.loginAction}>
                    {t("atExpiredContinue")}
                </a>
            </div>
        </Layout>
    );
}
