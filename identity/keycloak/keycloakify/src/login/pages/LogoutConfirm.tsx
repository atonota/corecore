// SPDX-License-Identifier: MIT
// Screen 9: sign out (logout-confirm.ftl). AJA-4508, decision note 0021 P4.
// G-163: the screen asks which sessions to close. There are three separate choices, as in the current theme.
// - This session: the form posts to the sign-out action. That action knows only this session.
// - Another session and every device: links to the device activity page of the account console.
//   That page signs out one session or every session. Back-channel logout then closes the matching app sessions.
// The page works without a preselected choice.
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "logout-confirm.ftl" }> };

/**
 * The login theme has no account console address. The link is built from the server path in front of
 * "/resources/" and the realm name, as in the current theme.
 */
export function deviceActivityUrl(kcContext: Props["kcContext"]): string {
    const resources = kcContext.url.resourcesPath ?? "";
    const cut = resources.indexOf("/resources/");
    const base = cut >= 0 ? resources.slice(0, cut) : "";
    return `${base}/realms/${encodeURIComponent(kcContext.realm.name)}/account/account-security/device-activity`;
}

export default function LogoutConfirm({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, logoutConfirm, client } = kcContext;
    const flow = useFormFlow(() => ({}));
    const devices = deviceActivityUrl(kcContext);
    const appUrl = !logoutConfirm.skipLink ? client?.baseUrl : undefined;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atLogoutTitle")}>
            <p className="at-lead">{t("atLogoutQuestion")}</p>
            {flow.loading && <Box kind="info">{t("atLogoutLoadingBox")}</Box>}
            <ul className="at-scopes">
                <li className="at-scope">
                    <h2 className="at-scope-title">{t("atLogoutThisTitle")}</h2>
                    <p className="at-note">{t("atLogoutThisText")}</p>
                    <form className="at-form" action={url.logoutConfirmAction} method="post" onSubmit={flow.onSubmit}>
                        <input type="hidden" name="session_code" value={logoutConfirm.code} />
                        <SubmitButton
                            loading={flow.loading}
                            label={t("atLogoutThis")}
                            loadingLabel={t("atLogoutLoadingButton")}
                            name="confirmLogout"
                            value={t("atLogoutThis")}
                        />
                    </form>
                </li>
                <li className="at-scope">
                    <h2 className="at-scope-title">{t("atLogoutOtherTitle")}</h2>
                    <p className="at-note">{t("atLogoutOtherText")}</p>
                    <a className="at-button" href={devices}>
                        {t("atLogoutOther")}
                    </a>
                </li>
                <li className="at-scope">
                    <h2 className="at-scope-title">{t("atLogoutAllTitle")}</h2>
                    <p className="at-note">{t("atLogoutAllText")}</p>
                    <a className="at-button" href={devices}>
                        {t("atLogoutAll")}
                    </a>
                </li>
            </ul>
            {appUrl && (
                <div className="at-links">
                    <a className="at-link" href={appUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            )}
        </Layout>
    );
}
