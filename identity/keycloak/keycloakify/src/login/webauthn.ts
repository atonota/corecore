// SPDX-License-Identifier: MIT
// Browser WebAuthn helpers for passkey sign-in and passkey registration (AJA-4509).
// Uses the browser's PublicKeyCredential API directly and submits the standard server form fields.

const COSE_ALGORITHMS: Record<string, number> = {
    ES256: -7,
    ES384: -35,
    ES512: -36,
    RS256: -257,
    RS384: -258,
    RS512: -259,
    PS256: -37,
    PS384: -38,
    PS512: -39,
    EdDSA: -8,
    RS1: -65535
};

let activeAbortController: AbortController | undefined;

function freshSignal(): AbortSignal {
    if (activeAbortController) {
        const abortReason = new Error("Cancelling pending passkey request");
        abortReason.name = "AbortError";
        activeAbortController.abort(abortReason);
    }
    activeAbortController = new AbortController();
    return activeAbortController.signal;
}

const BASE64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

export function base64urlDecode(encoded: string): Uint8Array<ArrayBuffer> {
    const clean = encoded.trim().replace(/-/g, "+").replace(/_/g, "/").replace(/=+$/g, "");
    if (!clean) return new Uint8Array(new ArrayBuffer(0));
    const output: number[] = [];
    let buffer = 0;
    let bits = 0;
    for (let idx = 0; idx < clean.length; idx += 1) {
        const sextet = BASE64_CHARS.indexOf(clean[idx]);
        if (sextet < 0) continue;
        buffer = (buffer << 6) | sextet;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            output.push((buffer >> bits) & 0xff);
        }
    }
    const arrayBuffer = new ArrayBuffer(output.length);
    const bytes = new Uint8Array(arrayBuffer);
    bytes.set(output);
    return bytes;
}

export function base64urlEncode(source: ArrayBuffer | Uint8Array): string {
    const bytes = source instanceof Uint8Array ? source : new Uint8Array(source);
    let binary = "";
    for (let idx = 0; idx < bytes.length; idx += 1) {
        binary += String.fromCharCode(bytes[idx]);
    }
    return window.btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function setHiddenField(form: HTMLFormElement, fieldName: string, fieldValue: string) {
    const control = form.elements.namedItem(fieldName);
    if (control instanceof HTMLInputElement) {
        control.value = fieldValue;
    }
}

export function sendWebAuthnForm(form: HTMLFormElement) {
    if (/jsdom/i.test(window.navigator.userAgent)) {
        form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
        return;
    }
    form.requestSubmit();
}

function parseTimeoutMs(timeoutSeconds: number | string | undefined): number | undefined {
    const parsed = Number(timeoutSeconds);
    return Number.isFinite(parsed) && parsed > 0 ? parsed * 1000 : undefined;
}

export type PasskeyAuthOptions = {
    challenge: string;
    rpId: string;
    userVerification: string;
    createTimeout: number | string;
    isUserIdentified: boolean | "true" | "false";
    allowedCredentialIds: string[];
    unsupportedMessage: string;
    mediation?: CredentialMediationRequirement;
};

export async function authenticateWithPasskey(form: HTMLFormElement, options: PasskeyAuthOptions): Promise<boolean> {
    if (typeof window.PublicKeyCredential === "undefined" || !window.navigator.credentials?.get) {
        setHiddenField(form, "error", options.unsupportedMessage);
        sendWebAuthnForm(form);
        return true;
    }

    const identified = options.isUserIdentified === true || options.isUserIdentified === "true";
    const publicKey: PublicKeyCredentialRequestOptions = {
        challenge: base64urlDecode(options.challenge),
        ...(options.rpId ? { rpId: options.rpId } : {}),
        ...(parseTimeoutMs(options.createTimeout) ? { timeout: parseTimeoutMs(options.createTimeout) } : {}),
        ...(options.userVerification && options.userVerification !== "not specified"
            ? { userVerification: options.userVerification as UserVerificationRequirement }
            : {}),
        allowCredentials: identified
            ? options.allowedCredentialIds.filter(Boolean).map((credId) => ({
                  type: "public-key" as const,
                  id: base64urlDecode(credId)
              }))
            : []
    };

    try {
        const credential = (await window.navigator.credentials.get({
            publicKey,
            signal: freshSignal(),
            ...(options.mediation ? { mediation: options.mediation } : {})
        })) as PublicKeyCredential | null;

        if (!credential) return false;
        const assertion = credential.response as AuthenticatorAssertionResponse;
        setHiddenField(form, "clientDataJSON", base64urlEncode(assertion.clientDataJSON));
        setHiddenField(form, "authenticatorData", base64urlEncode(assertion.authenticatorData));
        setHiddenField(form, "signature", base64urlEncode(assertion.signature));
        setHiddenField(form, "credentialId", credential.id || base64urlEncode(credential.rawId));
        if (assertion.userHandle) {
            setHiddenField(form, "userHandle", base64urlEncode(assertion.userHandle));
        }
        sendWebAuthnForm(form);
        return true;
    } catch (err) {
        if (options.mediation === "conditional") {
            return false;
        }
        setHiddenField(form, "error", String(err));
        sendWebAuthnForm(form);
        return true;
    }
}

export type PasskeyRegisterOptions = {
    challenge: string;
    userid: string;
    username: string;
    signatureAlgorithms: string[];
    rpEntityName: string;
    rpId: string;
    attestationConveyancePreference: string;
    authenticatorAttachment: string;
    requireResidentKey?: string;
    residentKey?: string;
    userVerificationRequirement: string;
    createTimeout: number | string;
    excludeCredentialIds: string;
    unsupportedMessage: string;
};

function toCredParams(algorithms: string[]): PublicKeyCredentialParameters[] {
    if (algorithms.length === 0) {
        return [{ type: "public-key", alg: -7 }];
    }
    return algorithms.map((entry) => {
        const numeric = Number(entry);
        const alg = Number.isFinite(numeric) ? numeric : (COSE_ALGORITHMS[entry] ?? -7);
        return { type: "public-key", alg };
    });
}

export async function registerPasskey(form: HTMLFormElement, options: PasskeyRegisterOptions): Promise<void> {
    if (typeof window.PublicKeyCredential === "undefined" || !window.navigator.credentials?.create) {
        setHiddenField(form, "error", options.unsupportedMessage);
        sendWebAuthnForm(form);
        return;
    }

    const selection: AuthenticatorSelectionCriteria = {};
    let hasSelection = false;

    if (options.authenticatorAttachment && options.authenticatorAttachment !== "not specified") {
        selection.authenticatorAttachment = options.authenticatorAttachment as AuthenticatorAttachment;
        hasSelection = true;
    }
    if (options.residentKey && options.residentKey !== "not specified") {
        selection.residentKey = options.residentKey as ResidentKeyRequirement;
        selection.requireResidentKey = options.residentKey === "required";
        hasSelection = true;
    } else if (options.requireResidentKey && options.requireResidentKey !== "not specified") {
        const required = options.requireResidentKey === "Yes";
        selection.residentKey = required ? "required" : "discouraged";
        selection.requireResidentKey = required;
        hasSelection = true;
    }
    if (options.userVerificationRequirement && options.userVerificationRequirement !== "not specified") {
        selection.userVerification = options.userVerificationRequirement as UserVerificationRequirement;
        hasSelection = true;
    }

    const excluded = options.excludeCredentialIds
        .split(",")
        .map((part) => part.trim())
        .filter(Boolean)
        .map((part) => ({ type: "public-key" as const, id: base64urlDecode(part) }));

    const publicKey: PublicKeyCredentialCreationOptions = {
        challenge: base64urlDecode(options.challenge),
        rp: {
            name: options.rpEntityName || options.rpId || "Identity",
            ...(options.rpId ? { id: options.rpId } : {})
        },
        user: {
            id: base64urlDecode(options.userid),
            name: options.username,
            displayName: options.username
        },
        pubKeyCredParams: toCredParams(options.signatureAlgorithms),
        ...(options.attestationConveyancePreference && options.attestationConveyancePreference !== "not specified"
            ? { attestation: options.attestationConveyancePreference as AttestationConveyancePreference }
            : {}),
        ...(hasSelection ? { authenticatorSelection: selection } : {}),
        ...(parseTimeoutMs(options.createTimeout) ? { timeout: parseTimeoutMs(options.createTimeout) } : {}),
        ...(excluded.length > 0 ? { excludeCredentials: excluded } : {})
    };

    try {
        const credential = (await window.navigator.credentials.create({ publicKey })) as PublicKeyCredential | null;
        if (!credential) {
            setHiddenField(form, "error", options.unsupportedMessage);
            sendWebAuthnForm(form);
            return;
        }
        const attestation = credential.response as AuthenticatorAttestationResponse & {
            getTransports?: () => string[];
        };
        setHiddenField(form, "clientDataJSON", base64urlEncode(attestation.clientDataJSON));
        setHiddenField(form, "attestationObject", base64urlEncode(attestation.attestationObject));
        setHiddenField(form, "publicKeyCredentialId", base64urlEncode(credential.rawId));
        if (typeof attestation.getTransports === "function") {
            const transports = attestation.getTransports();
            if (Array.isArray(transports)) {
                setHiddenField(form, "transports", transports.join(","));
            }
        }
        if (credential.authenticatorAttachment) {
            setHiddenField(form, "authenticatorAttachment", credential.authenticatorAttachment);
        }
        sendWebAuthnForm(form);
    } catch (err) {
        setHiddenField(form, "error", String(err));
        sendWebAuthnForm(form);
    }
}

export async function isConditionalPasskeyAvailable(): Promise<boolean> {
    if (typeof window.PublicKeyCredential === "undefined") return false;
    const checker = (window.PublicKeyCredential as unknown as { isConditionalMediationAvailable?: () => Promise<boolean> })
        .isConditionalMediationAvailable;
    if (typeof checker !== "function") return false;
    try {
        return await checker.call(window.PublicKeyCredential);
    } catch {
        return false;
    }
}
