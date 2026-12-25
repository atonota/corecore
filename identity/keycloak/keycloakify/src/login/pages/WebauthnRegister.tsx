// SPDX-License-Identifier: MIT
// Passkey registration screen (webauthn-register.ftl, AJA-4509).
import { useRef, useState, type FormEvent } from "react";
import type { KcContext } from "../KcContext";
import { Box, Checkbox, Field, Layout, SubmitButton, useTranslate, value } from "../ui";
import { registerPasskey } from "../webauthn";

type Props = { kcContext: Extract<KcContext, { pageId: "webauthn-register.ftl" }> };

export default function WebauthnRegister({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, message, isSetRetry, isAppInitiatedAction } = kcContext;
    const [loading, setLoading] = useState(false);
    const [labelError, setLabelError] = useState<string | undefined>(undefined);
    const labelInputRef = useRef<HTMLInputElement | null>(null);
    const readyToPost = useRef(false);

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atPasskeyRegisterDoneTitle")}>
                <Box kind="success">{t("atPasskeyRegisterDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const onSubmit = (event: FormEvent<HTMLFormElement>) => {
        if (readyToPost.current) {
            readyToPost.current = false;
            return;
        }
        const submitter = (event.nativeEvent as SubmitEvent).submitter;
        if (submitter?.hasAttribute("data-at-no-check")) return;

        event.preventDefault();
        if (loading) return;

        const formEl = event.currentTarget;
        const passkeyLabel = value(formEl, "authenticatorLabel").trim();
        if (!passkeyLabel) {
            setLabelError(t("atPasskeyNameEmpty"));
            labelInputRef.current?.focus();
            return;
        }
        setLabelError(undefined);
        setLoading(true);
        readyToPost.current = true;
        void registerPasskey(formEl, {
            challenge: kcContext.challenge,
            userid: kcContext.userid,
            username: kcContext.username,
            signatureAlgorithms: kcContext.signatureAlgorithms ?? [],
            rpEntityName: kcContext.rpEntityName,
            rpId: kcContext.rpId,
            attestationConveyancePreference: kcContext.attestationConveyancePreference,
            authenticatorAttachment: kcContext.authenticatorAttachment,
            requireResidentKey: kcContext.requireResidentKey,
            residentKey: kcContext.residentKey,
            userVerificationRequirement: kcContext.userVerificationRequirement,
            createTimeout: kcContext.createTimeout,
            excludeCredentialIds: kcContext.excludeCredentialIds ?? "",
            unsupportedMessage: t("atPasskeyUnsupported")
        });
    };

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atPasskeyRegisterTitle")}>
            <p className="at-lead">{t("atPasskeyRegisterLead")}</p>
            {loading ? (
                <Box kind="info">{t("atPasskeyRegisterLoadingBox")}</Box>
            ) : (
                !labelError && message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={onSubmit}>
                <input type="hidden" name="clientDataJSON" />
                <input type="hidden" name="attestationObject" />
                <input type="hidden" name="publicKeyCredentialId" />
                <input type="hidden" name="transports" />
                <input type="hidden" name="authenticatorAttachment" />
                <input type="hidden" name="error" />
                <Field
                    name="authenticatorLabel"
                    label={t("atPasskeyNameLabel")}
                    defaultValue={t("atPasskeyDefaultName")}
                    autoComplete="off"
                    help={t("atPasskeyNameHelp")}
                    error={labelError}
                    inputRef={(el) => {
                        labelInputRef.current = el;
                    }}
                />
                <Checkbox name="logout-sessions" label={t("atLogoutOthers")} defaultChecked />
                <SubmitButton loading={loading} label={t("atPasskeyRegisterSubmit")} loadingLabel={t("atSavingButton")} />
                {!isSetRetry && isAppInitiatedAction && (
                    <button type="submit" className="at-button" name="cancel-aia" value="true" formNoValidate data-at-no-check="">
                        {t("atCancel")}
                    </button>
                )}
            </form>
        </Layout>
    );
}
