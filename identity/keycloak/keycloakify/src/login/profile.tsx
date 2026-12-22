// SPDX-License-Identifier: MIT
// Accessible user profile fields for profile update and first-login profile review (AJA-4509).
// Uses radio buttons or checkboxes in place of native <select> menus (layout rule: zero <select> controls).
import { useId } from "react";
import type { Attribute } from "keycloakify/login/KcContext";
import type { KcContext } from "./KcContext";
import type { MessageKey, Translate } from "./messages";
import { Field, value, type Errors } from "./ui";

const KNOWN_LABELS: Record<string, MessageKey> = {
    firstName: "atFirstName",
    lastName: "atLastName",
    email: "atEmail",
    username: "atUsername"
};

const KNOWN_EMPTY: Record<string, MessageKey> = {
    firstName: "atFirstNameEmpty",
    lastName: "atLastNameEmpty",
    email: "atEmailEmpty",
    username: "atUsernameEmpty"
};

export function visibleAttributes(attributesByName: Record<string, Attribute>, emailAsUsername: boolean): Attribute[] {
    return Object.values(attributesByName).filter((attribute) => {
        if (attribute.name === "password" || attribute.name === "password-confirm") return false;
        if (emailAsUsername && attribute.name === "username" && "email" in attributesByName) return false;
        return true;
    });
}

export function attributeLabel(attribute: Attribute, t: Translate): string {
    const raw = (attribute.displayName ?? "").trim();
    const token = /^\$\{(.+)\}$/.exec(raw)?.[1];
    if (token) {
        return KNOWN_LABELS[token] ? t(KNOWN_LABELS[token]) : token;
    }
    if (raw) return raw;
    return KNOWN_LABELS[attribute.name] ? t(KNOWN_LABELS[attribute.name]) : attribute.name;
}

function attributeOptions(attribute: Attribute): string[] {
    const validatorKey = attribute.annotations.inputOptionsFromValidation;
    if (validatorKey) {
        const validator = (attribute.validators as Record<string, { options?: string[] } | undefined>)[validatorKey];
        if (validator?.options) return validator.options;
    }
    return attribute.validators.options?.options ?? [];
}

function optionText(attribute: Attribute, optionValue: string): string {
    const customLabel = attribute.annotations.inputOptionLabels?.[optionValue];
    if (customLabel && !customLabel.startsWith("${")) return customLabel;
    return optionValue;
}

function choiceType(attribute: Attribute): "radio" | "checkbox" | undefined {
    const kind = attribute.annotations.inputType;
    if (kind === "select" || kind === "select-radiobuttons") return "radio";
    if (kind === "multiselect" || kind === "multiselect-checkboxes") return "checkbox";
    return undefined;
}

export function checkProfileFields(form: HTMLFormElement, attributes: Attribute[], t: Translate): Errors {
    const errors: Errors = {};
    for (const attribute of attributes) {
        if (attribute.readOnly || attribute.annotations.inputType === "hidden") continue;
        const choice = choiceType(attribute);
        if (choice) {
            if (!attribute.required) continue;
            const controls = form.querySelectorAll<HTMLInputElement>(`input[name="${CSS.escape(attribute.name)}"]`);
            const anyChecked = Array.from(controls).some((control) => control.checked);
            if (!anyChecked) {
                errors[attribute.name] = t("atFieldEmpty", { field: attributeLabel(attribute, t) });
            }
            continue;
        }
        const fieldValue = value(form, attribute.name).trim();
        if (!fieldValue) {
            if (attribute.required) {
                const emptyKey = KNOWN_EMPTY[attribute.name];
                errors[attribute.name] = emptyKey ? t(emptyKey) : t("atFieldEmpty", { field: attributeLabel(attribute, t) });
            }
            continue;
        }
        if ((attribute.name === "email" || attribute.validators.email) && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(fieldValue)) {
            errors[attribute.name] = t("atEmailInvalid");
        }
    }
    return errors;
}

export function collectServerProfileErrors(
    attributes: Attribute[],
    messagesPerField: KcContext["messagesPerField"],
    t: Translate
): Errors {
    const errors: Errors = {};
    for (const attribute of attributes) {
        if (!messagesPerField.existsError(attribute.name)) continue;
        const raw = messagesPerField.get(attribute.name);
        errors[attribute.name] =
            attribute.name === "email" && /exist|already|zaten|mevcut/i.test(raw) ? t("atEmailExists") : raw;
    }
    return errors;
}

function TextareaField(props: {
    attribute: Attribute;
    label: string;
    error?: string;
    help?: string;
}) {
    const id = useId();
    const helpId = `${id}-help`;
    const errorId = `${id}-error`;
    const describedBy = [props.help ? helpId : "", props.error ? errorId : ""].filter(Boolean).join(" ") || undefined;
    return (
        <div className="at-field">
            <label className="at-label" htmlFor={id}>
                {props.label}
            </label>
            <textarea
                id={id}
                className="at-input at-textarea"
                name={props.attribute.name}
                defaultValue={props.attribute.value ?? ""}
                readOnly={props.attribute.readOnly}
                aria-invalid={props.error ? true : undefined}
                aria-describedby={describedBy}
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
        </div>
    );
}

function ChoiceField(props: {
    attribute: Attribute;
    kind: "radio" | "checkbox";
    label: string;
    error?: string;
}) {
    const errorId = useId();
    const options = attributeOptions(props.attribute);
    const selected = new Set(
        props.attribute.values && props.attribute.values.length > 0
            ? props.attribute.values
            : props.attribute.value
              ? [props.attribute.value]
              : []
    );
    return (
        <fieldset className="at-choices" aria-describedby={props.error ? errorId : undefined}>
            <legend className="at-label">{props.label}</legend>
            {options.map((optionValue) => (
                <label key={optionValue} className="at-check">
                    <input
                        type={props.kind}
                        name={props.attribute.name}
                        value={optionValue}
                        defaultChecked={selected.has(optionValue)}
                        disabled={props.attribute.readOnly}
                    />
                    <span>{optionText(props.attribute, optionValue)}</span>
                </label>
            ))}
            {props.error && (
                <p id={errorId} className="at-error">
                    {props.error}
                </p>
            )}
        </fieldset>
    );
}

export function ProfileFields(props: {
    attributes: Attribute[];
    t: Translate;
    errors: Errors;
    serverErrors: Errors;
    inputRef: (key: string) => (el: HTMLInputElement | null) => void;
}) {
    const { attributes, t, errors, serverErrors, inputRef } = props;

    return (
        <>
            {attributes.map((attribute) => {
                const rawType = attribute.annotations.inputType;
                if (rawType === "hidden") {
                    return <input key={attribute.name} type="hidden" name={attribute.name} defaultValue={attribute.value ?? ""} />;
                }
                const label = attributeLabel(attribute, t);
                const fieldError = errors[attribute.name] ?? serverErrors[attribute.name];
                const rawHelp = attribute.annotations.inputHelperTextAfter ?? attribute.annotations.inputHelperTextBefore;
                const help = rawHelp && !rawHelp.startsWith("${") ? rawHelp : undefined;

                const choice = choiceType(attribute);
                if (choice) {
                    return <ChoiceField key={attribute.name} attribute={attribute} kind={choice} label={label} error={fieldError} />;
                }
                if (rawType === "textarea") {
                    return <TextareaField key={attribute.name} attribute={attribute} label={label} error={fieldError} help={help} />;
                }

                const resolvedType =
                    rawType?.startsWith("html5-") ? rawType.slice(6) : attribute.name === "email" ? "email" : (rawType ?? "text");
                const autoComplete =
                    attribute.autocomplete ??
                    (attribute.name === "firstName"
                        ? "given-name"
                        : attribute.name === "lastName"
                          ? "family-name"
                          : attribute.name === "email"
                            ? "email"
                            : attribute.name === "username"
                              ? "username"
                              : undefined);

                return (
                    <Field
                        key={attribute.name}
                        name={attribute.name}
                        label={label}
                        type={resolvedType}
                        inputMode={resolvedType === "email" ? "email" : undefined}
                        autoComplete={autoComplete}
                        defaultValue={attribute.value ?? ""}
                        help={help}
                        error={fieldError}
                        inputRef={inputRef(attribute.name)}
                    />
                );
            })}
        </>
    );
}
