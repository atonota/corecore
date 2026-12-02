// Screen 2: create an account (register.ftl).
// Team B PO decision (AJA-6227): direct sign-up stays closed (G-79). The trial page uses this design.
import type { KcContext } from "../KcContext";
import { Box, Field, Layout, PasswordField, SubmitButton, useFormFlow, useTranslate, value, type Errors } from "../ui";

type Props = { kcContext: Extract<KcContext, { pageId: "register.ftl" }> };

const ORDER = ["firstName", "lastName", "username", "email", "password", "password-confirm"] as const;

export default function Register({ kcContext }: Props) {
    const { t, lang } = useTranslate(kcContext);
    const { url, realm, messagesPerField, message } = kcContext;
    const minLength = Number(kcContext.passwordPolicies?.length ?? 0);
    const askUsername = !realm.registrationEmailAsUsername;

    const flow = useFormFlow((form) => {
        const password = value(form, "password");
        const confirm = value(form, "password-confirm");
        return {
            firstName: value(form, "firstName").trim() ? undefined : t("atFirstNameEmpty"),
            lastName: value(form, "lastName").trim() ? undefined : t("atLastNameEmpty"),
            username: askUsername && !value(form, "username").trim() ? t("atEmailEmpty") : undefined,
            email: value(form, "email").trim() ? undefined : t("atEmailEmpty"),
            password: !password
                ? t("atPasswordEmpty")
                : minLength && password.length < minLength
                  ? t("atPasswordShort", { n: minLength })
                  : undefined,
            "password-confirm": !confirm ? t("atConfirmEmpty") : confirm !== password ? t("atPasswordMismatch") : undefined
        };
    });

    if (message?.type === "success") {
        return (
            <Layout kcContext={kcContext} t={t} lang={lang} title={t("atRegisterDoneTitle")}>
                <Box kind="success">{t("atRegisterDoneBoxNoEmail")}</Box>
                <p className="at-note">{t("atRegisterDoneNote")}</p>
                <div className="at-links">
                    <a className="at-link" href={url.loginUrl}>
                        {t("atBackToLogin")}
                    </a>
                </div>
            </Layout>
        );
    }

    // Server field errors. The "address already used" error gets the design text.
    const server: Errors = {};
    for (const name of ORDER) {
        if (!messagesPerField.existsError(name)) continue;
        const text = messagesPerField.get(name);
        server[name] = name === "email" && /exist|kayıtlı|zaten|already/i.test(text) ? t("atEmailExists") : text;
    }
    const shown = (name: string) => flow.errors[name] ?? server[name];
    const count = ORDER.filter((name) => shown(name)).length;

    return (
        <Layout kcContext={kcContext} t={t} lang={lang} title={t("atRegisterTitle")}>
            <p className="at-lead">{t("atRegisterLead")}</p>
            {flow.loading ? (
                <Box kind="info">{t("atRegisterLoadingBox")}</Box>
            ) : count > 0 ? (
                <Box kind="error">{t("atFormErrors", { n: count })}</Box>
            ) : (
                message?.type === "error" && <Box kind="error">{message.summary}</Box>
            )}
            <form className="at-form" action={url.registrationAction} method="post" noValidate onSubmit={flow.onSubmit}>
                <Field name="firstName" label={t("atFirstName")} autoComplete="given-name" error={shown("firstName")} inputRef={flow.ref("firstName")} />
                <Field name="lastName" label={t("atLastName")} autoComplete="family-name" error={shown("lastName")} inputRef={flow.ref("lastName")} />
                {askUsername && <Field name="username" label={t("atEmail")} autoComplete="username" error={shown("username")} inputRef={flow.ref("username")} />}
                <Field
                    name="email"
                    label={t("atEmail")}
                    type="email"
                    inputMode="email"
                    autoComplete="email"
                    error={shown("email")}
                    inputRef={flow.ref("email")}
                />
                <PasswordField
                    t={t}
                    name="password"
                    label={t("atPassword")}
                    autoComplete="new-password"
                    help={minLength ? t("atPasswordMin", { n: minLength }) : undefined}
                    error={shown("password")}
                    inputRef={flow.ref("password")}
                />
                <PasswordField
                    t={t}
                    name="password-confirm"
                    label={t("atPasswordConfirm")}
                    autoComplete="new-password"
                    error={shown("password-confirm")}
                    inputRef={flow.ref("password-confirm")}
                />
                <SubmitButton loading={flow.loading} label={t("atRegisterTitle")} loadingLabel={t("atRegisterLoadingButton")} />
            </form>
            <p className="at-note">
                {t("atHaveAccount")}{" "}
                <a className="at-link" href={url.loginUrl}>
                    {t("atSignIn")}
                </a>
            </p>
        </Layout>
    );
}
