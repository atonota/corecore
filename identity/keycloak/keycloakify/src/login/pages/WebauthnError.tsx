// SPDX-License-Identifier: MIT
// Passkey failure recovery screen (webauthn-error.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, TryAnotherWay, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "webauthn-error.ftl" }> };

export default function WebauthnError({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, message, execution, isAppInitiatedAction, auth } = kcContext;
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

    const errorText = message?.summary?.trim() || t("atPasskeyErrorDefault");

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atPasskeyErrorTitle")}>
            <p className="at-lead">{t("atPasskeyErrorLead")}</p>
            {flow.loading ? <Box kind="info">{t("atPasskeyAuthLoadingBox")}</Box> : <Box kind="error">{errorText}</Box>}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={flow.onSubmit}>
                <input type="hidden" name="authenticationExecution" value={execution} />
                <input type="hidden" name="isSetRetry" value="retry" />
                <SubmitButton loading={flow.loading} label={t("atTryAgain")} loadingLabel={t("atOtpLoadingButton")} name="try-again" />
            </form>
            {isAppInitiatedAction && (
                <form className="at-form" action={url.loginAction} method="post">
                    <button type="submit" className="at-button" name="cancel-aia" value="true">
                        {t("atCancel")}
                    </button>
                </form>
            )}
            <TryAnotherWay show={auth?.showTryAnotherWayLink} action={url.loginAction} t={t} />
        </Layout>
    );
}
