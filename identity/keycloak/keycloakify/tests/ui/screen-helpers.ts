// SPDX-License-Identifier: MIT
// Shared setup and assertions of the sign-in screen tests (AJA-6228).
import { expect } from "vitest";
import { fireEvent, screen } from "@testing-library/react";

/** Starts each screen test from an empty session and the root address. */
export function resetScreenState() {
    window.sessionStorage.clear();
    window.history.replaceState(null, "", "/");
}

export const form = () => document.querySelector("form") as HTMLFormElement;
export const submitButton = () => form().querySelector('button[type="submit"]') as HTMLButtonElement;

/** Fills a field and keeps React's value tracker in step. */
export function type(label: string | RegExp, value: string) {
    fireEvent.change(screen.getByLabelText(label, { selector: "input" }), { target: { value } });
}

/** Infrastructure traces that must not reach the screen. */
export function expectNoInfraTrace() {
    const html = document.documentElement.outerHTML;
    expect(html).not.toMatch(/keycloak/i);
    expect(html).not.toMatch(/patternfly/i);
    expect(html).not.toMatch(/class="[^"]*\b(pf-|kc[A-Z])/);
    // The product name comes from the realm display name, never from the theme (brand.env is the one source).
    expect(document.title).toMatch(/ - Sample Brand$/);
}

/** An error text is tied to its field and the field is marked invalid. */
export function expectFieldError(label: string | RegExp, text: string) {
    const input = screen.getByLabelText(label, { selector: "input" });
    expect(input.getAttribute("aria-invalid")).toBe("true");
    const ids = (input.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean);
    const described = ids.map((id) => document.getElementById(id)?.textContent ?? "").join(" ");
    expect(described).toContain(text);
}

export function expectLoading(buttonText: string, boxText: string) {
    const button = submitButton();
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(button.textContent).toBe(buttonText);
    expect(screen.getByRole("status").textContent).toContain(boxText);
}

/** A second press while loading does not send the form again. */
export function expectSecondSubmitBlocked() {
    const event = new Event("submit", { bubbles: true, cancelable: true });
    form().dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
}

export async function viWait(assertion: () => void) {
    let lastError: unknown;
    for (let attempt = 0; attempt < 20; attempt += 1) {
        try {
            assertion();
            return;
        } catch (err) {
            lastError = err;
            await new Promise((resolve) => setTimeout(resolve, 10));
        }
    }
    throw lastError;
}
