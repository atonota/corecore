// Shared parts of the sign-in screens (AJA-6228).
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import type { KcContext } from "./KcContext";
import { pickLang, translator, type Lang, type Translate } from "./messages";
import "./idpass.css";
import { startFocusMode } from "./focus";

export type ScreenState = "empty" | "error" | "loading" | "success";

export function useTranslate(kcContext: KcContext): { t: Translate; lang: Lang } {
    const lang = pickLang(kcContext.locale?.currentLanguageTag);
    return { t: translator(lang), lang };
}

/** Page frame: brand, one card and the language links. */
export function Layout(props: { kcContext: KcContext; t: Translate; lang: Lang; title: string; children: ReactNode }) {
    const { kcContext, t, lang, title, children } = props;

    // The product name is never written into the theme. It is the realm display name, which the realm
    // file reads from IDENTITY_BRAND_NAME (brand.env, PRODUCT_NAME). The old theme reads it the same way.
    const brand = (kcContext.realm.displayName ?? "").trim();

    useEffect(() => {
        document.documentElement.lang = lang;
        document.title = brand ? `${title} - ${brand}` : title;
        startFocusMode();
    }, [lang, title, brand]);

    const others = (kcContext.locale?.supported ?? []).filter((l) => pickLang(l.languageTag) !== lang);

    return (
        <div className="at-page">
            <div className="at-brand">
                {/* The mark is a fixed small "i". Turkish upper case would turn it into a dotted capital I. */}
                <span className="at-brand-mark" data-at-brand-mark aria-hidden="true">
                    i
                </span>
                {brand && <span>{brand}</span>}
            </div>
            <main className="at-card">
                <h1 className="at-title">{title}</h1>
                {children}
            </main>
            {others.length > 0 && (
                <nav className="at-languages" aria-label={t("atLanguages")}>
                    {others.map((l) => {
                        const target = pickLang(l.languageTag);
                        return (
                            <a key={l.languageTag} className="at-link" href={l.url} hrefLang={target} lang={target}>
                                {t(target === "en" ? "atLanguageEn" : "atLanguageTr")}
                            </a>
                        );
                    })}
                </nav>
            )}
        </div>
    );
}

/** Message box. Errors are alerts. Information and success are status messages. */
export function Box(props: { kind: "error" | "info" | "success"; children: ReactNode }) {
    return (
        <p className="at-box" data-kind={props.kind} role={props.kind === "error" ? "alert" : "status"}>
            {props.children}
        </p>
    );
}

/** A message the server sent with the page. Errors are alerts. Warnings and information are status messages. */
export function ServerMessage(props: { message: KcContext["message"] }) {
    const summary = props.message?.summary?.trim();
    if (!props.message || !summary) return null;
    const kind = props.message.type === "error" ? "error" : props.message.type === "success" ? "success" : "info";
    return <Box kind={kind}>{summary}</Box>;
}

type FieldProps = {
    name?: string;
    label: string;
    type?: string;
    autoComplete?: string;
    inputMode?: "numeric" | "email" | "text";
    defaultValue?: string;
    help?: string;
    error?: string;
    code?: boolean;
    inputRef?: (el: HTMLInputElement | null) => void;
    after?: ReactNode;
};

/** Label, input, help text and error text. The error sits right under the field. */
export function Field(props: FieldProps) {
    const id = useId();
    const helpId = `${id}-help`;
    const errorId = `${id}-error`;
    const describedBy = [props.help ? helpId : "", props.error ? errorId : ""].filter(Boolean).join(" ") || undefined;
    return (
        <div className="at-field">
            <label className="at-label" htmlFor={id}>
                {props.label}
            </label>
            <input
                ref={props.inputRef}
                id={id}
                className="at-input"
                name={props.name}
                type={props.type ?? "text"}
                autoComplete={props.autoComplete}
                inputMode={props.inputMode}
                defaultValue={props.defaultValue}
                aria-invalid={props.error ? true : undefined}
                aria-describedby={describedBy}
                data-code={props.code ? "" : undefined}
                spellCheck={false}
            />
            {props.help && (
                <p id={helpId} className="at-help">
                    {props.help}
                </p>
            )}
            {props.error && (
                <p id={errorId} className="at-error">
                    {props.error}
                </p>
            )}
            {props.after}
        </div>
    );
}

/** A password field with its own "show password" button. */
export function PasswordField(props: Omit<FieldProps, "type" | "after"> & { t: Translate }) {
    const [shown, setShown] = useState(false);
    const { t, ...field } = props;
    return (
        <Field
            {...field}
            type={shown ? "text" : "password"}
            after={
                <div className="at-password-row">
                    <button type="button" className="at-link-button" aria-pressed={shown} onClick={() => setShown(!shown)}>
                        {t("atShowPassword")}
                    </button>
                </div>
            }
        />
    );
}

/**
 * Hidden user name for password managers (AJA-648).
 * No "name", so the server never gets it. type="text": managers skip type="hidden".
 */
export function AccountField(props: { username: string | undefined }) {
    if (!props.username) return null;
    return (
        <div hidden aria-hidden="true">
            <input type="text" autoComplete="username" tabIndex={-1} defaultValue={props.username} readOnly />
        </div>
    );
}

export function Checkbox(props: { name: string; label: string; defaultChecked?: boolean }) {
    return (
        <label className="at-check">
            <input type="checkbox" name={props.name} defaultChecked={props.defaultChecked} />
            <span>{props.label}</span>
        </label>
    );
}

/** The main button. While loading it keeps focus, says what happens and cannot be pressed again. */
export function SubmitButton(props: { loading: boolean; label: string; loadingLabel: string; name?: string; value?: string; onClick?: () => void }) {
    return (
        <button
            type="submit"
            className="at-button"
            data-primary=""
            name={props.name}
            value={props.value}
            aria-disabled={props.loading || undefined}
            aria-busy={props.loading || undefined}
            onClick={props.onClick}
        >
            {props.loading ? props.loadingLabel : props.label}
        </button>
    );
}

export type Errors = Partial<Record<string, string>>;

/**
 * Form flow: check on submit, show errors, move focus to the first wrong field, then lock while loading.
 * `check` returns field errors in screen order. An empty result lets the browser send the form.
 */
export function useFormFlow(check: (form: HTMLFormElement) => Errors) {
    const [errors, setErrors] = useState<Errors>({});
    const [loading, setLoading] = useState(false);
    const inputs = useRef(new Map<string, HTMLInputElement>());

    const ref = (key: string) => (el: HTMLInputElement | null) => {
        if (el) inputs.current.set(key, el);
        else inputs.current.delete(key);
    };

    const onSubmit = (event: FormEvent<HTMLFormElement>) => {
        if (loading) {
            event.preventDefault();
            return;
        }
        // A cancel button sends the form without checks.
        const submitter = (event.nativeEvent as SubmitEvent).submitter;
        if (submitter?.hasAttribute("data-at-no-check")) return;
        const found = check(event.currentTarget);
        const keys = Object.keys(found).filter((k) => found[k]);
        setErrors(found);
        if (keys.length > 0) {
            event.preventDefault();
            inputs.current.get(keys[0])?.focus();
            return;
        }
        setLoading(true);
    };

    return { errors, loading, ref, onSubmit, errorCount: Object.values(errors).filter(Boolean).length };
}

/** Reads one field value of the form by name. */
export function value(form: HTMLFormElement, name: string): string {
    const el = form.elements.namedItem(name);
    if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) return el.value;
    return "";
}

/** Secondary form that switches to the authenticator chooser when another sign-in method exists. */
export function TryAnotherWay(props: { show: boolean | undefined; action: string; t: Translate }) {
    if (!props.show) return null;
    return (
        <form className="at-links" action={props.action} method="post">
            <input type="hidden" name="tryAnotherWay" value="on" />
            <button type="submit" className="at-link-button">
                {props.t("atTryAnotherWay")}
            </button>
        </form>
    );
}
