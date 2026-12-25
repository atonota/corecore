// SPDX-License-Identifier: MIT
// TOTP authenticator app setup screen (login-config-totp.ftl, AJA-4509).
import type { FormEvent } from "react";
import type { KcContext } from "../KcContext";
import { Box, Checkbox, Field, Layout, SubmitButton, useFormFlow, useTranslate, value } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-config-totp.ftl" }> };

const KNOWN_APPS: Record<string, string> = {
    totpAppFreeOTPName: "FreeOTP",
    totpAppGoogleName: "Google Authenticator",
    totpAppMicrosoftAuthenticatorName: "Microsoft Authenticator"
};

function appTitle(rawKey: string): string {
    const clean = rawKey.replace(/^\$\{|\}$/g, "").trim();
    return KNOWN_APPS[clean] ?? clean;
}

export default function LoginConfigTotp({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, totp, mode, messagesPerField, message, isAppInitiatedAction } = kcContext;
    const requireDeviceName = (totp.otpCredentials?.length ?? 0) >= 1;

    const flow = useFormFlow((form) => ({
        totp: value(form, "totp").trim() ? undefined : t("atOtpEmpty"),
        userLabel: requireDeviceName && !value(form, "userLabel").trim() ? t("atTotpDeviceEmpty") : undefined
    }));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atTotpDoneTitle")}>
                <Box kind="success">{t("atTotpDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const totpServerError = messagesPerField.existsError("totp") ? t("atOtpInvalid") : undefined;
    const labelServerError = messagesPerField.existsError("userLabel") ? messagesPerField.get("userLabel") : undefined;
    const algorithmLabel =
        typeof totp.policy.getAlgorithmKey === "function" ? totp.policy.getAlgorithmKey() : totp.policy.algorithm;

    const onSubmit = (event: FormEvent<HTMLFormElement>) => {
        flow.onSubmit(event);
        if (event.defaultPrevented) return;
        const codeInput = event.currentTarget.elements.namedItem("totp");
        if (codeInput instanceof HTMLInputElement) {
            codeInput.value = codeInput.value.replace(/\s+/g, "");
        }
    };

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atTotpSetupTitle")}>
            <p className="at-lead">{t("atTotpSetupLead")}</p>
            <ol className="at-list at-steps">
                <li>
                    <p>{t("atTotpStep1")}</p>
                    <ul className="at-list">
                        {totp.supportedApplications.map((appKey) => (
                            <li key={appKey}>{appTitle(appKey)}</li>
                        ))}
                    </ul>
                </li>
                {mode === "manual" ? (
                    <>
                        <li>
                            <p>{t("atTotpManualStep2")}</p>
                            <code className="at-secret">{totp.totpSecretEncoded}</code>
                            <div className="at-links">
                                <a className="at-link" href={totp.qrUrl}>
                                    {t("atTotpScanQr")}
                                </a>
                            </div>
                        </li>
                        <li>
                            <p>{t("atTotpManualStep3")}</p>
                            <ul className="at-list">
                                <li>
                                    {t("atTotpType")}: {t(totp.policy.type === "hotp" ? "atTotpTypeHotp" : "atTotpTypeTotp")}
                                </li>
                                <li>
                                    {t("atTotpAlgorithm")}: {algorithmLabel}
                                </li>
                                <li>
                                    {t("atTotpDigits")}: {totp.policy.digits}
                                </li>
                                {totp.policy.type === "totp" ? (
                                    <li>
                                        {t("atTotpInterval")}: {totp.policy.period}
                                    </li>
                                ) : (
                                    <li>
                                        {t("atTotpCounter")}: {totp.policy.initialCounter}
                                    </li>
                                )}
                            </ul>
                        </li>
                    </>
                ) : (
                    <li>
                        <p>{t("atTotpStep2Qr")}</p>
                        <img className="at-qr" src={`data:image/png;base64,${totp.totpSecretQrCode}`} alt={t("atTotpQrAlt")} />
                        <div className="at-links">
                            <a className="at-link" href={totp.manualUrl}>
                                {t("atTotpUnableToScan")}
                            </a>
                        </div>
                    </li>
                )}
                <li>
                    <p>{t("atTotpStep3")}</p>
                </li>
            </ol>
            {flow.loading ? (
                <Box kind="info">{t("atOtpLoadingBox")}</Box>
            ) : (
                !totpServerError && !labelServerError && message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={onSubmit}>
                <input type="hidden" name="totpSecret" value={totp.totpSecret} />
                {mode && <input type="hidden" name="mode" value={mode} />}
                <Field
                    name="totp"
                    label={t("atOtpLabel")}
                    autoComplete="one-time-code"
                    inputMode="numeric"
                    help={t("atOtpHelp")}
                    code
                    error={flow.errors.totp ?? totpServerError}
                    inputRef={flow.ref("totp")}
                />
                <Field
                    name="userLabel"
                    label={t("atTotpDeviceLabel")}
                    autoComplete="off"
                    help={t("atTotpDeviceHelp")}
                    error={flow.errors.userLabel ?? labelServerError}
                    inputRef={flow.ref("userLabel")}
                />
                <Checkbox name="logout-sessions" label={t("atLogoutOthers")} defaultChecked />
                <SubmitButton loading={flow.loading} label={t("atSave")} loadingLabel={t("atSavingButton")} />
                {isAppInitiatedAction && (
                    <button type="submit" className="at-button" name="cancel-aia" value="true" formNoValidate data-at-no-check="">
                        {t("atCancel")}
                    </button>
                )}
            </form>
        </Layout>
    );
}
