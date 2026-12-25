// SPDX-License-Identifier: MIT
// Passkey authentication screen (webauthn-authenticate.ftl, AJA-4509).
import { useRef, useState, type FormEvent } from "react";
import type { KcContext } from "../KcContext";
import { Box, Layout, SubmitButton, TryAnotherWay, useTranslate } from "../ui";
import { authenticateWithPasskey } from "../webauthn";

type Props = { kcContext: Extract<KcContext, { pageId: "webauthn-authenticate.ftl" }> };

export default function WebauthnAuthenticate({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, realm, message, authenticators, shouldDisplayAuthenticators, auth, properties } = kcContext;
    const [loading, setLoading] = useState(false);
    const readyToPost = useRef(false);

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

    const registeredKeys = authenticators?.authenticators ?? [];
    const trialUrl = properties?.IDPASS_TRIAL_URL?.trim();
    const signUpUrl = trialUrl || (realm.registrationAllowed && !kcContext.registrationDisabled ? url.registrationUrl : undefined);

    const onSubmit = (event: FormEvent<HTMLFormElement>) => {
        if (readyToPost.current) {
            readyToPost.current = false;
            return;
        }
        event.preventDefault();
        if (loading) return;
        setLoading(true);
        const formEl = event.currentTarget;
        readyToPost.current = true;
        void authenticateWithPasskey(formEl, {
            challenge: kcContext.challenge,
            rpId: kcContext.rpId,
            userVerification: kcContext.userVerification,
            createTimeout: kcContext.createTimeout,
            isUserIdentified: kcContext.isUserIdentified,
            allowedCredentialIds: registeredKeys.map((entry) => entry.credentialId),
            unsupportedMessage: t("atPasskeyUnsupported")
        }).then((sent) => {
            if (!sent) {
                readyToPost.current = false;
                setLoading(false);
            }
        });
    };

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atPasskeyLoginTitle")}>
            <p className="at-lead">{t("atPasskeyLoginLead")}</p>
            {loading ? (
                <Box kind="info">{t("atPasskeyAuthLoadingBox")}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            {shouldDisplayAuthenticators && registeredKeys.length > 0 && (
                <>
                    <h2 className="at-subtitle">{t("atPasskeyListTitle")}</h2>
                    <ul className="at-passkey-list">
                        {registeredKeys.map((entry) => (
                            <li key={entry.credentialId} className="at-passkey-item">
                                <span className="at-choice-title">{entry.label}</span>
                                <span className="at-choice-help">{t("atPasskeyCreatedAt", { date: entry.createdAt })}</span>
                            </li>
                        ))}
                    </ul>
                </>
            )}
            <form className="at-form" action={url.loginAction} method="post" onSubmit={onSubmit}>
                <input type="hidden" name="clientDataJSON" />
                <input type="hidden" name="authenticatorData" />
                <input type="hidden" name="signature" />
                <input type="hidden" name="credentialId" />
                <input type="hidden" name="userHandle" />
                <input type="hidden" name="error" />
                <SubmitButton loading={loading} label={t("atPasskeySignInSubmit")} loadingLabel={t("atOtpLoadingButton")} />
            </form>
            <TryAnotherWay show={auth?.showTryAnotherWayLink} action={url.loginAction} t={t} />
            {signUpUrl && (
                <p className="at-note">
                    {t("atNoAccount")}{" "}
                    <a className="at-link" href={signUpUrl}>
                        {t("atCreateAccount")}
                    </a>
                </p>
            )}
        </Layout>
    );
}
