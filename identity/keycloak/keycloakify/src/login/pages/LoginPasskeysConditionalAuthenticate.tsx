// SPDX-License-Identifier: MIT
// Conditional passkey sign-in screen (login-passkeys-conditional-authenticate.ftl, AJA-4509).
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { KcContext } from "../KcContext";
import { Box, Field, Layout, SubmitButton, TryAnotherWay, useTranslate } from "../ui";
import { authenticateWithPasskey, isConditionalPasskeyAvailable } from "../webauthn";

type Props = { kcContext: Extract<KcContext, { pageId: "login-passkeys-conditional-authenticate.ftl" }> };

export default function LoginPasskeysConditionalAuthenticate({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, realm, message, messagesPerField, authenticators, shouldDisplayAuthenticators, login, usernameHidden, auth, properties } =
        kcContext;
    const [loading, setLoading] = useState(false);
    const [conditionalReady, setConditionalReady] = useState(false);
    const webauthnFormRef = useRef<HTMLFormElement | null>(null);
    const readyToPost = useRef(false);

    useEffect(() => {
        let active = true;
        const identified = kcContext.isUserIdentified === true || kcContext.isUserIdentified === "true";
        if (identified) return;
        void isConditionalPasskeyAvailable().then((available) => {
            if (!active || !available || !webauthnFormRef.current) return;
            setConditionalReady(true);
            readyToPost.current = true;
            void authenticateWithPasskey(webauthnFormRef.current, {
                challenge: kcContext.challenge,
                rpId: kcContext.rpId,
                userVerification: kcContext.userVerification,
                createTimeout: kcContext.createTimeout,
                isUserIdentified: false,
                allowedCredentialIds: [],
                unsupportedMessage: t("atPasskeyUnsupported"),
                mediation: "conditional"
            }).then((sent) => {
                if (!sent) readyToPost.current = false;
            });
        });
        return () => {
            active = false;
        };
    }, [kcContext.challenge, kcContext.createTimeout, kcContext.isUserIdentified, kcContext.rpId, kcContext.userVerification, t]);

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
    const usernameError = messagesPerField.existsError("username") ? messagesPerField.get("username") : undefined;
    const trialUrl = properties?.IDPASS_TRIAL_URL?.trim();
    const signUpUrl = trialUrl || (realm.registrationAllowed && !kcContext.registrationDisabled ? url.registrationUrl : undefined);

    const onPasskeySubmit = (event: FormEvent<HTMLFormElement>) => {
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
            <p className="at-lead">{t("atPasskeyConditionalLead")}</p>
            {loading ? (
                <Box kind="info">{t("atPasskeyAuthLoadingBox")}</Box>
            ) : (
                !usernameError && message?.type === "error" && <Box kind="error">{message.summary}</Box>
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
            {realm.password && !usernameHidden && (conditionalReady || Boolean(usernameError)) && (
                <form className="at-form" action={url.loginAction} method="post">
                    <Field
                        name="username"
                        label={t("atPasskeyAutofillLabel")}
                        autoComplete="username webauthn"
                        defaultValue={login.username ?? ""}
                        error={usernameError}
                    />
                </form>
            )}
            <form ref={webauthnFormRef} className="at-form" action={url.loginAction} method="post" onSubmit={onPasskeySubmit}>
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
