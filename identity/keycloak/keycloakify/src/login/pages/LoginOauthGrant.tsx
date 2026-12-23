// Screen 5: consent (login-oauth-grant.ftl). An app asks for access to the account.
// Each permission is written in everyday words. The technical scope name never shows.
import { useRef } from "react";
import type { KcContext } from "../KcContext";
import type { MessageKey } from "../messages";
import type { Translate } from "../messages";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-oauth-grant.ftl" }> };

const SCOPES: Record<string, MessageKey> = {
    profileScopeConsentText: "atGrantProfile",
    emailScopeConsentText: "atGrantEmail",
    organizationScopeConsentText: "atGrantOrganization",
    rolesScopeConsentText: "atGrantRoles",
    phoneScopeConsentText: "atGrantPhone",
    addressScopeConsentText: "atGrantAddress",
    offlineAccessScopeConsentText: "atGrantOffline"
};

/** "${key}" texts are message keys. Known keys get everyday words, unknown keys a general line. */
function scopeText(text: string, t: Translate): string {
    const key = /^\$\{(.+)\}$/.exec(text.trim())?.[1];
    if (!key) return text;
    return t(SCOPES[key] ?? "atGrantOther");
}

function appName(kcContext: Props["kcContext"]): string {
    const name = kcContext.client.name ?? "";
    if (name && !name.startsWith("${")) return name;
    return kcContext.oauth.client && !kcContext.oauth.client.startsWith("${") ? kcContext.oauth.client : kcContext.client.clientId;
}

export default function LoginOauthGrant({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, oauth, message } = kcContext;
    const app = appName(kcContext);
    const cancelling = useRef(false);
    const flow = useFormFlow(() => ({}));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atGrantDoneTitle")}>
                <Box kind="success">{t("atGrantDoneBox", { app })}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const failed = message?.type === "error";
    const scopes = [...new Set(oauth.clientScopesRequested.map((s) => scopeText(s.consentScreenText, t)))];

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atGrantTitle", { app })}>
            <p className="at-lead">{t("atGrantLead", { app })}</p>
            <ul className="at-list">
                {scopes.map((text) => (
                    <li key={text}>{text}</li>
                ))}
            </ul>
            <p className="at-note">{t("atGrantNote")}</p>
            {flow.loading ? <Box kind="info">{t("atGrantLoadingBox")}</Box> : failed && <Box kind="error">{t("atGrantError")}</Box>}
            <form
                className="at-form"
                action={url.oauthAction}
                method="post"
                onSubmit={(event) => {
                    if (cancelling.current && !flow.loading) return;
                    flow.onSubmit(event);
                }}
            >
                <input type="hidden" name="code" value={oauth.code} />
                <div className="at-actions" data-even="">
                    <SubmitButton
                        loading={flow.loading}
                        label={t(failed ? "atTryAgain" : "atGrantAllow")}
                        loadingLabel={t("atSavingButton")}
                        name="accept"
                        value="yes"
                        onClick={() => (cancelling.current = false)}
                    />
                    <button type="submit" className="at-button" name="cancel" value="no" onClick={() => (cancelling.current = true)}>
                        {t("atCancel")}
                    </button>
                </div>
            </form>
        </Layout>
    );
}
