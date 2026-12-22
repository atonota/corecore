// SPDX-License-Identifier: MIT
// Sign-in method selection screen (select-authenticator.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import type { MessageKey, Translate } from "../messages";
import { Box, Layout, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "select-authenticator.ftl" }> };

const DISPLAY_NAMES: Record<string, MessageKey> = {
    "auth-username-password-form-display-name": "atAuthPasswordName",
    "otp-display-name": "atAuthOtpName",
    "webauthn-display-name": "atAuthPasskeyName",
    "webauthn-passwordless-display-name": "atAuthPasskeyName",
    "magiclink-display-name": "atAuthMagicLinkName",
    "recovery-authn-codes-display-name": "atAuthRecoveryName",
    "auth-recovery-code-display-name": "atAuthRecoveryName"
};

const HELP_TEXTS: Record<string, MessageKey> = {
    "auth-username-password-form-help-text": "atAuthPasswordHelp",
    "otp-help-text": "atAuthOtpHelp",
    "webauthn-help-text": "atAuthPasskeyHelp",
    "webauthn-passwordless-help-text": "atAuthPasskeyHelp",
    "magiclink-help-text": "atAuthMagicLinkHelp",
    "recovery-authn-codes-help-text": "atAuthRecoveryHelp",
    "auth-recovery-code-help-text": "atAuthRecoveryHelp"
};

function cleanToken(raw: string): string {
    return raw.replace(/^\$\{|\}$/g, "").trim();
}

function isTechnicalKey(raw: string): boolean {
    return /\$\{|-display-name$|-help-text$|keycloak|patternfly/i.test(raw);
}

function selectionTitle(rawName: string, t: Translate): string {
    const key = cleanToken(rawName);
    if (DISPLAY_NAMES[key]) return t(DISPLAY_NAMES[key]);
    return isTechnicalKey(rawName) ? t("atAuthOtherName") : key;
}

function selectionHelp(rawHelp: string, t: Translate): string {
    const key = cleanToken(rawHelp);
    if (HELP_TEXTS[key]) return t(HELP_TEXTS[key]);
    return isTechnicalKey(rawHelp) ? t("atAuthOtherHelp") : key;
}

export default function SelectAuthenticator({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, auth, message } = kcContext;
    const flow = useFormFlow(() => ({}));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atLoginDoneTitle")}>
                <Box kind="success">{t("atSignInDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const selections = auth.authenticationSelections ?? [];

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atSelectAuthTitle")}>
            <p className="at-lead">{t("atSelectAuthLead")}</p>
            {flow.loading ? (
                <Box kind="info">{t("atLoginLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <ul className="at-choice-list">
                    {selections.map((selection) => (
                        <li key={selection.authExecId}>
                            <button
                                type="submit"
                                className="at-choice"
                                name="authenticationExecution"
                                value={selection.authExecId}
                                aria-disabled={flow.loading || undefined}
                            >
                                <span className="at-choice-title">{selectionTitle(selection.displayName, t)}</span>
                                <span className="at-choice-help">{selectionHelp(selection.helpText, t)}</span>
                            </button>
                        </li>
                    ))}
                </ul>
            </form>
        </Layout>
    );
}
