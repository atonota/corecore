// SPDX-License-Identifier: MIT
// Identity provider first-login profile review screen (idp-review-user-profile.ftl, AJA-4509).
import type { KcContext } from "../KcContext";
import { ProfileFields, checkProfileFields, collectServerProfileErrors, visibleAttributes } from "../profile";
import { Box, Layout, SubmitButton, useFormFlow, useTranslate } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "idp-review-user-profile.ftl" }> };

export default function IdpReviewUserProfile({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, realm, profile, messagesPerField, message } = kcContext;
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
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atIdpReviewTitle")}>
            <p className="at-lead">{t("atIdpReviewLead")}</p>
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
                <SubmitButton loading={flow.loading} label={t("atContinue")} loadingLabel={t("atSavingButton")} />
            </form>
        </Layout>
    );
}
