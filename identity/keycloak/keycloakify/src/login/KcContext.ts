import type { ExtendKcContext } from "keycloakify/login/KcContext";

// IDPASS_TRIAL_URL: the trial page. The "create an account" link of the sign-in screen goes there (AJA-6227, Team B PO decision).
export type KcContextExtension = { themeName: "atonota"; properties: { IDPASS_TRIAL_URL?: string } };

// eslint-disable-next-line @typescript-eslint/no-empty-object-type
export type KcContextExtensionPerPage = {};

export type KcContext = ExtendKcContext<KcContextExtension, KcContextExtensionPerPage>;
