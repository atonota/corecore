// SPDX-License-Identifier: MIT
// Recovery authentication codes setup screen (login-recovery-authn-code-config.ftl, AJA-4509).
import { useId, useState } from "react";
import type { KcContext } from "../KcContext";
import { Box, Checkbox, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-recovery-authn-code-config.ftl" }> };

function formatRecoveryCode(rawCode: string): string {
    const clean = rawCode.trim();
    if (clean.length >= 12) {
        return `${clean.slice(0, 4)}-${clean.slice(4, 8)}-${clean.slice(8)}`;
    }
    return clean;
}

export default function LoginRecoveryAuthnCodeConfig({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, message, recoveryAuthnCodesConfigBean, isAppInitiatedAction } = kcContext;
    const [copied, setCopied] = useState(false);
    const confirmErrorId = useId();

    const flow = useFormFlow((form) => {
        const confirmInput = form.elements.namedItem("recoveryCodesConfirmed");
        const checked = confirmInput instanceof HTMLInputElement && confirmInput.checked;
        return {
            recoveryCodesConfirmed: checked ? undefined : t("atRecoveryConfirmError")
        };
    });

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atRecoveryConfigDoneTitle")}>
                <Box kind="success">{t("atRecoveryConfigDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const formattedCodes = (recoveryAuthnCodesConfigBean.generatedRecoveryAuthnCodesList ?? []).map(formatRecoveryCode);

    const formattedTimestamp = () => {
        const dateObj = new Date(recoveryAuthnCodesConfigBean.generatedAt || Date.now());
        return new Intl.DateTimeFormat(lang, { dateStyle: "long", timeStyle: "short" }).format(dateObj);
    };

    const numberedLines = () => formattedCodes.map((codeText, idx) => `${idx + 1}: ${codeText}`).join("\r\n");

    const buildTextDocument = () =>
        `${t("atRecoveryFileHeader")}\n\n${numberedLines()}\n\n${t("atRecoveryFileDescription")}\n\n${t("atRecoveryFileDate")} ${formattedTimestamp()}`;

    const copyCodes = () => {
        const textToCopy = numberedLines();
        if (window.navigator.clipboard?.writeText) {
            void window.navigator.clipboard.writeText(textToCopy).catch(() => undefined);
        }
        try {
            const area = document.createElement("textarea");
            area.value = textToCopy;
            document.body.appendChild(area);
            area.select();
            document.execCommand?.("copy");
            document.body.removeChild(area);
        } catch {
            // Clipboard API path above already attempted the copy.
        }
        setCopied(true);
    };

    const downloadCodes = () => {
        const link = document.createElement("a");
        link.setAttribute("href", `data:text/plain;charset=utf-8,${encodeURIComponent(buildTextDocument())}`);
        link.setAttribute("download", "recovery-codes.txt");
        link.hidden = true;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
    };

    const printCodes = () => {
        const printWin = window.open();
        if (!printWin) return;
        const doc = printWin.document;
        doc.title = t("atRecoveryConfigTitle");
        doc.documentElement.lang = lang;

        const addParagraph = (paragraphText: string) => {
            const p = doc.createElement("p");
            p.textContent = paragraphText;
            doc.body.appendChild(p);
        };

        addParagraph(t("atRecoveryFileHeader"));
        const listEl = doc.createElement("ol");
        for (const codeText of formattedCodes) {
            const li = doc.createElement("li");
            li.textContent = codeText;
            listEl.appendChild(li);
        }
        doc.body.appendChild(listEl);
        addParagraph(t("atRecoveryFileDescription"));
        addParagraph(`${t("atRecoveryFileDate")} ${formattedTimestamp()}`);
        printWin.print();
        printWin.close();
    };

    const confirmError = flow.errors.recoveryCodesConfirmed;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atRecoveryConfigTitle")}>
            <p className="at-lead">{t("atRecoveryConfigLead")}</p>
            <div className="at-note-box" role="note" aria-label={t("atWarningLabel")}>
                <h2 className="at-subtitle">{t("atRecoveryWarningTitle")}</h2>
                <p>{t("atRecoveryWarningBody")}</p>
            </div>
            <ol className="at-recovery-codes">
                {formattedCodes.map((codeText) => (
                    <li key={codeText}>{codeText}</li>
                ))}
            </ol>
            <div className="at-actions" data-even="">
                <button type="button" className="at-button" onClick={printCodes}>
                    {t("atRecoveryPrint")}
                </button>
                <button type="button" className="at-button" onClick={downloadCodes}>
                    {t("atRecoveryDownload")}
                </button>
                <button type="button" className="at-button" onClick={copyCodes}>
                    {t("atRecoveryCopy")}
                </button>
            </div>
            {copied && !flow.loading && <Box kind="info">{t("atRecoveryCopiedBox")}</Box>}
            {flow.loading ? (
                <Box kind="info">{t("atRecoveryConfigLoadingBox")}</Box>
            ) : confirmError ? (
                <Box kind="error">{confirmError}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <input
                    type="hidden"
                    name="generatedRecoveryAuthnCodes"
                    value={recoveryAuthnCodesConfigBean.generatedRecoveryAuthnCodesAsString}
                />
                <input type="hidden" name="generatedAt" value={String(recoveryAuthnCodesConfigBean.generatedAt)} />
                <input type="hidden" name="userLabel" value={t("atRecoveryLabelDefault")} />
                <div className="at-field">
                    <label className="at-check">
                        <input
                            ref={flow.ref("recoveryCodesConfirmed")}
                            type="checkbox"
                            name="recoveryCodesConfirmed"
                            aria-invalid={confirmError ? true : undefined}
                            aria-describedby={confirmError ? confirmErrorId : undefined}
                        />
                        <span>{t("atRecoveryConfirmCheck")}</span>
                    </label>
                    {confirmError && (
                        <p id={confirmErrorId} className="at-error">
                            {confirmError}
                        </p>
                    )}
                </div>
                <Checkbox name="logout-sessions" label={t("atLogoutOthers")} defaultChecked />
                <SubmitButton loading={flow.loading} label={t("atRecoveryComplete")} loadingLabel={t("atSavingButton")} />
                {isAppInitiatedAction && (
                    <button type="submit" className="at-button" name="cancel-aia" value="true" formNoValidate data-at-no-check="">
                        {t("atRecoveryCancel")}
                    </button>
                )}
            </form>
        </Layout>
    );
}
