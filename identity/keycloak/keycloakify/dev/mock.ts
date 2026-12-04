// AJA-6228: Keycloak context mocks for the idp pass screen tests.
import { createGetKcContextMock } from "keycloakify/login/KcContext";
import type { KcContext } from "../src/login/KcContext";

const { getKcContextMock } = createGetKcContextMock({
    kcContextExtension: { themeName: "atonota", properties: { IDPASS_TRIAL_URL: "" } },
    // Same values as the platform realm (realm/platform-realm.json).
    overrides: { realm: { registrationEmailAsUsername: true, internationalizationEnabled: true } },
    kcContextExtensionPerPage: {}
});

type PageId = KcContext["pageId"];

/** Field errors as Keycloak gives them. Keys are field names, values are the server text. */
export function fieldErrors(errors: Record<string, string>): KcContext["messagesPerField"] {
    const has = (name: string) => name in errors;
    return {
        existsError: (...names: string[]) => names.some(has),
        exists: has,
        get: (name: string) => errors[name] ?? "",
        printIfExists: <T extends string>(name: string, text: T) => (has(name) ? text : undefined),
        getFirstError: (...names: string[]) => errors[names.find(has) ?? ""] ?? ""
    };
}

export function mock<P extends PageId>(pageId: P, overrides: Record<string, unknown> = {}, lang = "tr") {
    const ctx = getKcContextMock({ pageId, overrides: overrides as never }) as Extract<KcContext, { pageId: P }>;
    (ctx as KcContext).locale = {
        currentLanguageTag: lang,
        supported: [
            { languageTag: "tr", label: "Türkçe", url: "/?kc_locale=tr" },
            { languageTag: "en", label: "English", url: "/?kc_locale=en" }
        ]
    };
    if (overrides.messagesPerField) (ctx as KcContext).messagesPerField = overrides.messagesPerField as KcContext["messagesPerField"];
    return ctx;
}
