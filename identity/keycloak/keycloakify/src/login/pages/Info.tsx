// SPDX-License-Identifier: MIT
// Screen 11: information page (info.ftl). AJA-4508, decision note 0021 P4.
// Keycloak sends a message key as the header and the names of the actions that are still due.
// Known keys get everyday words. Unknown keys get a general line, never the technical name.
import type { KcContext } from "../KcContext";
import type { MessageKey } from "../messages";
import { Layout, ServerMessage, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "info.ftl" }> };

const HEADERS: Record<string, MessageKey> = {
    emailVerifiedMessageHeader: "atEmailVerifiedTitle",
    emailVerifiedAlreadyMessageHeader: "atEmailVerifiedTitle"
};

const ACTIONS: Record<string, MessageKey> = {
    VERIFY_EMAIL: "atVerifyTitle",
    UPDATE_PASSWORD: "atUpdateTitle",
    CONFIGURE_TOTP: "atActionTotp",
    UPDATE_PROFILE: "atActionProfile",
    "webauthn-register": "atActionPasskey",
    "webauthn-register-passwordless": "atActionPasskey"
};

export default function Info({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { messageHeader, message, requiredActions, skipLink, pageRedirectUri, actionUri, client } = kcContext;
    const title = t((messageHeader && HEADERS[messageHeader]) || "atInfoTitle");

    // The same order as the current theme: back to the page that asked, then the pending action, then the app.
    const link = skipLink
        ? undefined
        : pageRedirectUri
          ? { href: pageRedirectUri, text: t("atBackToApp") }
          : actionUri
            ? { href: actionUri, text: t("atContinue") }
            : client?.baseUrl
              ? { href: client.baseUrl, text: t("atBackToApp") }
              : undefined;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={title}>
            <ServerMessage message={message} />
            {requiredActions && requiredActions.length > 0 && (
                <ul className="at-list">
                    {requiredActions.map((action) => (
                        <li key={action}>{t(ACTIONS[action] ?? "atActionOther")}</li>
                    ))}
                </ul>
            )}
            {link && (
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={link.href}>
                        {link.text}
                    </a>
                </div>
            )}
        </Layout>
    );
}
