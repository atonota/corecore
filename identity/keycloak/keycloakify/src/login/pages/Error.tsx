// SPDX-License-Identifier: MIT
// Screen 10: error page (error.ftl). AJA-4508, decision note 0021 P4.
// The server text is shown as plain text. It is never read as HTML.
import type { KcContext } from "../KcContext";
import { Box, Layout, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "error.ftl" }> };

export default function ErrorPage({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { message, client, skipLink } = kcContext;
    const summary = message?.summary?.trim();
    const appUrl = !skipLink ? client?.baseUrl : undefined;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atErrorTitle")}>
            <Box kind="error">{summary || t("atErrorGeneric")}</Box>
            {appUrl && (
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={appUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            )}
        </Layout>
    );
}
