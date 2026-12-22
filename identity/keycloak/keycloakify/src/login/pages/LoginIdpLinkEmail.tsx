// SPDX-License-Identifier: MIT
// Identity provider account link email confirmation screen (login-idp-link-email.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-idp-link-email.ftl" }> };

export default function LoginIdpLinkEmail({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, idpAlias, brokerContext, message } = kcContext;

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
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atIdpEmailTitle")}>
            <p className="at-lead">{t("atIdpEmailLead", { idp: idpAlias, user: brokerContext.username })}</p>
            {message?.type === "error" && <Box kind="error">{message.summary}</Box>}
            {message && message.type !== "error" && <Box kind="info">{message.summary}</Box>}
            <div className="at-actions">
                <a className="at-button" data-primary="" href={url.loginAction}>
                    {t("atContinue")}
                </a>
            </div>
            <p className="at-note">
                {t("atIdpEmailQuestion")}{" "}
                <a className="at-link" href={url.loginAction}>
                    {t("atIdpEmailResend")}
                </a>
            </p>
        </Layout>
    );
}
