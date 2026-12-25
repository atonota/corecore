// SPDX-License-Identifier: MIT
// User profile update screen (login-update-profile.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { ProfileFields, checkProfileFields, collectServerProfileErrors, visibleAttributes } from "../profile";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "login-update-profile.ftl" }> };

export default function LoginUpdateProfile({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, realm, profile, messagesPerField, message, isAppInitiatedAction } = kcContext;
    const attributes = visibleAttributes(profile.attributesByName, realm.registrationEmailAsUsername);
    const flow = useFormFlow((form) => checkProfileFields(form, attributes, t));

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atProfileDoneTitle")}>
                <Box kind="success">{t("atProfileDoneBox")}</Box>
                <div className="at-actions">
                    <a className="at-button" data-primary="" href={url.loginUrl}>
                        {t("atBackToApp")}
                    </a>
                </div>
            </Layout>
        );
    }

    const serverErrors = collectServerProfileErrors(attributes, messagesPerField, t);
    const errorCount = attributes.filter((attr) => Boolean(flow.errors[attr.name] ?? serverErrors[attr.name])).length;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atProfileTitle")}>
            <p className="at-lead">{t("atProfileLead")}</p>
            {flow.loading ? (
                <Box kind="info">{t("atProfileLoadingBox")}</Box>
            ) : errorCount > 0 ? (
                <Box kind="error">{t("atFormErrors", { n: errorCount })}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.loginAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <ProfileFields
                    attributes={attributes}
                    t={t}
                    errors={flow.errors}
                    serverErrors={serverErrors}
                    inputRef={flow.ref}
                />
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
