// SPDX-License-Identifier: MIT
// Screen 7: verify the email address (login-verify-email.ftl). AJA-4508, decision note 0021 P4.
// The resend link is one full action sentence, as in the current theme.
import type { KcContext } from "../KcContext";
import { Layout, ServerMessage, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-verify-email.ftl" }> };

export default function LoginVerifyEmail({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, user, message } = kcContext;
    const email = user?.email?.trim();

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atVerifyTitle")}>
            <ServerMessage message={message} />
            <p className="at-lead">{email ? t("atVerifySent", { email }) : t("atVerifySentNoEmail")}</p>
            <div className="at-links">
                <p className="at-note">{t("atVerifyNotArrived")}</p>
                <a className="at-link" href={url.loginAction}>
                    {t("atVerifyResend")}
                </a>
            </div>
        </Layout>
    );
}
