// AJA-6228: sign-in screens of the identity product (G-80). Written before the screens.
// Design: AJA-6227 "tasarim" document. Each screen has four states: empty, error, loading and success.
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import KcPage from "../../src/login/KcPage";
import { fieldErrors, mock } from "../../dev/mock";

beforeEach(() => {
    window.sessionStorage.clear();
    window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

const form = () => document.querySelector("form") as HTMLFormElement;
const submitButton = () => form().querySelector('button[type="submit"]') as HTMLButtonElement;

/** Fills a field and keeps React's value tracker in step. */
function type(label: string | RegExp, value: string) {
    fireEvent.change(screen.getByLabelText(label, { selector: "input" }), { target: { value } });
}

/** Infrastructure traces that must not reach the screen. */
function expectNoInfraTrace() {
    const html = document.documentElement.outerHTML;
    expect(html).not.toMatch(/keycloak/i);
    expect(html).not.toMatch(/patternfly/i);
    expect(html).not.toMatch(/class="[^"]*\b(pf-|kc[A-Z])/);
    // The product name comes from the realm display name, never from the theme (brand.env is the one source).
    expect(document.title).toMatch(/ - Sample Brand$/);
}

/** An error text is tied to its field and the field is marked invalid. */
function expectFieldError(label: string | RegExp, text: string) {
    const input = screen.getByLabelText(label, { selector: "input" });
    expect(input.getAttribute("aria-invalid")).toBe("true");
    const ids = (input.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean);
    const described = ids.map((id) => document.getElementById(id)?.textContent ?? "").join(" ");
    expect(described).toContain(text);
}

function expectLoading(buttonText: string, boxText: string) {
    const button = submitButton();
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(button.textContent).toBe(buttonText);
    expect(screen.getByRole("status").textContent).toContain(boxText);
}

/** A second press while loading does not send the form again. */
function expectSecondSubmitBlocked() {
    const event = new Event("submit", { bubbles: true, cancelable: true });
    form().dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
}

describe("Ekran 1: Giriş", () => {
    test("boş durum: başlık, açıklama ve alanlar tasarımdaki gibidir", () => {
        render(<KcPage kcContext={mock("login.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Giriş yapın");
        expect(screen.getByText("Hesabınızın e-posta adresini ve parolasını yazın.")).toBeTruthy();
        const email = screen.getByLabelText("E-posta", { selector: "input" });
        expect(email.getAttribute("autocomplete")).toBe("username");
        expect(screen.getByLabelText("Parola", { selector: "input" }).getAttribute("autocomplete")).toBe("current-password");
        expect(screen.queryByRole("alert")).toBeNull();
        expectNoInfraTrace();
    });

    test("klavye sırası: Parolamı unuttum giriş düğmesinden sonra gelir", () => {
        render(<KcPage kcContext={mock("login.ftl", { realm: { resetPasswordAllowed: true, rememberMe: true } })} />);
        const forgot = screen.getByRole("link", { name: "Parolamı unuttum" });
        const button = screen.getByRole("button", { name: "Giriş yap" });
        expect(button.compareDocumentPosition(forgot) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
        expect(screen.getByRole("checkbox", { name: "Beni hatırla" })).toBeTruthy();
        expect(screen.getByRole("button", { name: "Parolayı gösterin" })).toBeTruthy();
    });

    test("parolayı gösterin düğmesi alanın türünü değiştirir ve durumunu bildirir", () => {
        render(<KcPage kcContext={mock("login.ftl")} />);
        const toggle = screen.getByRole("button", { name: "Parolayı gösterin" });
        const password = screen.getByLabelText("Parola", { selector: "input" });
        expect(password.getAttribute("type")).toBe("password");
        expect(toggle.getAttribute("aria-pressed")).toBe("false");
        fireEvent.click(toggle);
        expect(password.getAttribute("type")).toBe("text");
        expect(toggle.getAttribute("aria-pressed")).toBe("true");
    });

    test("hata durumu: boş alanlar kendi adıyla bildirilir ve odak ilk alana gider", () => {
        render(<KcPage kcContext={mock("login.ftl")} />);
        fireEvent.submit(form());
        expectFieldError("E-posta", "E-posta alanı boş. E-posta adresinizi yazın.");
        expectFieldError("Parola", "Parola alanı boş. Parolanızı yazın.");
        expect(document.activeElement).toBe(screen.getByLabelText("E-posta", { selector: "input" }));
        expect(submitButton().getAttribute("aria-busy")).not.toBe("true");
    });

    test("hata durumu: sunucu hatası kişinin hesabı olup olmadığını söylemez", () => {
        render(<KcPage kcContext={mock("login.ftl", { messagesPerField: fieldErrors({ username: "Invalid username or password." }), message: { type: "error", summary: "Invalid username or password." } })} />);
        expect(screen.getByRole("alert").textContent).toBe("E-posta ya da parola yanlış. Bilgilerinizi denetleyin ve yeniden deneyin.");
    });

    test("yükleniyor durumu: düğme kilitlenir, alanlar dolu kalır", () => {
        render(<KcPage kcContext={mock("login.ftl")} />);
        type("E-posta", "ada@example.com");
        type("Parola", "uzun-bir-parola");
        fireEvent.submit(form());
        expectLoading("Giriş yapılıyor…", "Bilgilerinizi denetliyoruz.");
        expect((screen.getByLabelText("E-posta", { selector: "input" }) as HTMLInputElement).value).toBe("ada@example.com");
        expectSecondSubmitBlocked();
    });

    test("başarılı durum: başlık sonucu söyler", () => {
        render(<KcPage kcContext={mock("login.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Giriş yaptınız");
        expect(screen.getByRole("status").textContent).toContain("Giriş başarılı. Sizi uygulamaya götürüyoruz.");
        expect(screen.getByRole("link", { name: "Uygulamaya dönün" })).toBeTruthy();
    });

    test("Hesap açın bağlantısı deneme sayfasına gider", () => {
        render(<KcPage kcContext={mock("login.ftl", { properties: { IDPASS_TRIAL_URL: "https://trial.example.test/deneme/" } })} />);
        expect(screen.getByRole("link", { name: "Hesap açın" }).getAttribute("href")).toBe("https://trial.example.test/deneme/");
    });

    test("İngilizce metinler tasarımdaki gibidir", () => {
        render(<KcPage kcContext={mock("login.ftl", {}, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Sign in");
        expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
        expect(document.documentElement.lang).toBe("en");
    });
});

describe("Ekran 2: Kayıt", () => {
    test("boş durum ve parola kuralı", () => {
        render(<KcPage kcContext={mock("register.ftl", { passwordPolicies: { length: 12 } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Hesap açın");
        for (const label of ["Ad", "Soyad", "E-posta", "Parola", "Parolayı yeniden yazın"]) {
            expect(screen.getByLabelText(label, { selector: "input" })).toBeTruthy();
        }
        expect(screen.getByText("En az 12 karakter yazın.")).toBeTruthy();
        expectNoInfraTrace();
    });

    test("hata durumu: form hatası sayıyı söyler, alan hataları alanın altındadır", () => {
        render(<KcPage kcContext={mock("register.ftl", { passwordPolicies: { length: 12 } })} />);
        type("Ad", "Ada");
        type("Soyad", "Kaya");
        type("E-posta", "ada@example.com");
        type("Parola", "kisa");
        type("Parolayı yeniden yazın", "baska");
        fireEvent.submit(form());
        expect(screen.getByRole("alert").textContent).toBe("Formda 2 hata var. Hatalı alanları düzeltin.");
        expectFieldError("Parola", "Parola çok kısa. En az 12 karakter yazın.");
        expectFieldError("Parolayı yeniden yazın", "İki parola aynı değil. Parolayı yeniden yazın.");
        expect(document.activeElement).toBe(screen.getByLabelText("Parola", { selector: "input" }));
    });

    test("hata durumu: kayıtlı e-posta sunucudan gelir", () => {
        render(<KcPage kcContext={mock("register.ftl", { messagesPerField: fieldErrors({ email: "Email already exists." }) })} />);
        expectFieldError("E-posta", "Bu e-posta adresiyle bir hesap var. Giriş yapmayı deneyin.");
    });

    test("yükleniyor ve başarılı durum", () => {
        render(<KcPage kcContext={mock("register.ftl", { passwordPolicies: { length: 12 } })} />);
        type("Ad", "Ada");
        type("Soyad", "Kaya");
        type("E-posta", "ada@example.com");
        type("Parola", "uzun-bir-parola");
        type("Parolayı yeniden yazın", "uzun-bir-parola");
        fireEvent.submit(form());
        expectLoading("Hesap açılıyor…", "Hesabınızı açıyoruz.");
        cleanup();
        render(<KcPage kcContext={mock("register.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Hesabınız açıldı");
    });
});

describe("Ekran 3a: Parola unutma", () => {
    test("dört durum", () => {
        render(<KcPage kcContext={mock("login-reset-password.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Parolanızı sıfırlayın");
        fireEvent.submit(form());
        expectFieldError("E-posta", "E-posta alanı boş. E-posta adresinizi yazın.");
        type("E-posta", "ada@example.com");
        fireEvent.submit(form());
        expectLoading("Gönderiliyor…", "E-postanızı gönderiyoruz.");
        expectNoInfraTrace();
        cleanup();
        render(<KcPage kcContext={mock("login-reset-password.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("E-postanızı açın");
        expect(screen.getByRole("status").textContent).toContain("Bu adres kayıtlıysa size bir e-posta gönderdik.");
    });
});

describe("Ekran 3b: Yeni parola", () => {
    test("gizli kullanıcı adı alanı korunur (AJA-648)", () => {
        render(<KcPage kcContext={mock("login-update-password.ftl", { auth: { attemptedUsername: "ada@example.com" } })} />);
        const hidden = form().querySelector('input[autocomplete="username"]') as HTMLInputElement;
        expect(hidden).toBeTruthy();
        expect(hidden.type).toBe("text");
        expect(hidden.hasAttribute("name")).toBe(false);
        expect(hidden.value).toBe("ada@example.com");
        expect(hidden.tabIndex).toBe(-1);
        expect(hidden.closest("[aria-hidden='true']")).toBeTruthy();
        expect(screen.getByLabelText("Yeni parola", { selector: "input" }).getAttribute("autocomplete")).toBe("new-password");
    });

    test("dört durum", () => {
        render(<KcPage kcContext={mock("login-update-password.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Yeni parola belirleyin");
        expect(screen.getByRole("checkbox", { name: "Öteki cihazlardaki oturumları kapatın" })).toBeTruthy();
        fireEvent.submit(form());
        expectFieldError("Yeni parola", "Yeni parola alanı boş. Yeni parolanızı yazın.");
        type("Yeni parola", "uzun-bir-parola");
        type("Yeni parolayı yeniden yazın", "baska-bir-parola");
        fireEvent.submit(form());
        expectFieldError("Yeni parolayı yeniden yazın", "İki parola aynı değil. Yeni parolayı yeniden yazın.");
        type("Yeni parolayı yeniden yazın", "uzun-bir-parola");
        fireEvent.submit(form());
        expectLoading("Kaydediliyor…", "Parolanızı kaydediyoruz.");
        cleanup();
        render(<KcPage kcContext={mock("login-update-password.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Parolanız değişti");
    });
});

describe("Ekran 4: Tek kullanımlık kod", () => {
    test("tek alan, sayısal klavye ve tek kullanımlık kod önerisi", () => {
        render(<KcPage kcContext={mock("login-otp.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kodu yazın");
        const code = screen.getByLabelText("Tek kullanımlık kod", { selector: "input" });
        expect(code.getAttribute("inputmode")).toBe("numeric");
        expect(code.getAttribute("autocomplete")).toBe("one-time-code");
        expect(code.getAttribute("name")).toBe("otp");
        expect(form().querySelectorAll("input:not([type=hidden]):not([type=radio])")).toHaveLength(1);
        expectNoInfraTrace();
    });

    test("dört durum", () => {
        render(<KcPage kcContext={mock("login-otp.ftl")} />);
        fireEvent.submit(form());
        expectFieldError("Tek kullanımlık kod", "Kod alanı boş. Uygulamadaki kodu yazın.");
        type("Tek kullanımlık kod", "482 913");
        fireEvent.submit(form());
        expectLoading("Doğrulanıyor…", "Kodu denetliyoruz.");
        cleanup();
        render(<KcPage kcContext={mock("login-otp.ftl", { messagesPerField: fieldErrors({ totp: "Invalid authenticator code." }) })} />);
        expectFieldError("Tek kullanımlık kod", "Kod yanlış ya da süresi doldu. Uygulamadaki yeni kodu yazın.");
        cleanup();
        render(<KcPage kcContext={mock("login-otp.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kod doğru");
    });
});

describe("Ekran 5: Onay", () => {
    const grant = { oauth: { client: "Muhasebe", code: "c", clientScopesRequested: [{ consentScreenText: "${profileScopeConsentText}" }, { consentScreenText: "${emailScopeConsentText}" }, { consentScreenText: "${organizationScopeConsentText}" }] }, client: { clientId: "muhasebe", name: "Muhasebe", attributes: {} } };

    test("izinler günlük dille yazılır, teknik ad görünmez", () => {
        render(<KcPage kcContext={mock("login-oauth-grant.ftl", grant)} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Muhasebe izin istiyor");
        const items = within(screen.getByRole("list")).getAllByRole("listitem").map((li) => li.textContent);
        expect(items).toEqual(["Adınız ve soyadınız", "E-posta adresiniz", "Kuruluşunuzun adı"]);
        expect(document.body.textContent).not.toMatch(/ScopeConsentText|\$\{/);
        const allow = screen.getByRole("button", { name: "İzin verin" });
        const cancel = screen.getByRole("button", { name: "Vazgeçin" });
        expect(allow.getAttribute("name")).toBe("accept");
        expect(cancel.getAttribute("name")).toBe("cancel");
        expect(allow.compareDocumentPosition(cancel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
        expectNoInfraTrace();
    });

    test("hata, yükleniyor ve başarılı durum", () => {
        render(<KcPage kcContext={mock("login-oauth-grant.ftl", { ...grant, message: { type: "error", summary: "x" } })} />);
        expect(screen.getByRole("alert").textContent).toBe("İzniniz kaydedilemedi. Bağlantınızı denetleyin. Sonra yeniden deneyin.");
        expect(screen.getByRole("button", { name: "Yeniden deneyin" })).toBeTruthy();
        cleanup();
        render(<KcPage kcContext={mock("login-oauth-grant.ftl", grant)} />);
        fireEvent.click(screen.getByRole("button", { name: "İzin verin" }));
        fireEvent.submit(form());
        expectLoading("Kaydediliyor…", "İzninizi kaydediyoruz.");
        cleanup();
        render(<KcPage kcContext={mock("login-oauth-grant.ftl", { ...grant, message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("İzin verildi");
    });
});

describe("Ekran 6: Yeniden giriş (hassas iş kuralı, 2 Aralık 2026)", () => {
    const reauth = { auth: { showUsername: true, attemptedUsername: "ada@example.com" }, usernameHidden: true, login: { username: "ada@example.com" } };

    test.each([
        ["UPDATE_PASSWORD", "Parolanızı değiştirmek için parolanızı yeniden girin."],
        ["delete_credential:otp-1", "İki adımlı doğrulamayı kapatmak için parolanızı yeniden girin."],
        ["UPDATE_EMAIL", "E-posta adresinizi değiştirmek için parolanızı yeniden girin."]
    ])("hassas iş %s önce parolayı yeniden ister", (action, text) => {
        window.history.replaceState(null, "", `/?kc_action=${encodeURIComponent(action)}&prompt=login`);
        render(<KcPage kcContext={mock("login.ftl", reauth)} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kimliğinizi doğrulayın");
        expect(screen.getByText(text)).toBeTruthy();
        expect(screen.getByText("Hesap: ada@example.com")).toBeTruthy();
        // The address is text only. The person cannot change it.
        expect(screen.queryByLabelText("E-posta", { selector: "input" })).toBeNull();
        // Without the password the form does not go on.
        fireEvent.submit(form());
        expectFieldError("Parola", "Parola alanı boş. Parolanızı yazın.");
        expect(submitButton().getAttribute("aria-busy")).not.toBe("true");
        // No link skips the step. Only the cancel button leaves, back to the account page.
        expect(screen.queryByRole("link", { name: /Hesap açın|atla|skip/i })).toBeNull();
        expect(screen.getByRole("button", { name: "Vazgeçin" })).toBeTruthy();
        expectNoInfraTrace();
    });

    test("işin adı sonraki sayfada da korunur", () => {
        window.history.replaceState(null, "", "/?kc_action=UPDATE_PASSWORD");
        render(<KcPage kcContext={mock("login.ftl", reauth)} />);
        cleanup();
        window.history.replaceState(null, "", "/login-actions/authenticate?execution=x");
        render(<KcPage kcContext={mock("login.ftl", { ...reauth, messagesPerField: fieldErrors({ password: "Invalid password." }) })} />);
        expect(screen.getByText("Parolanızı değiştirmek için parolanızı yeniden girin.")).toBeTruthy();
        expectFieldError("Parola", "Parola yanlış. Parolanızı yeniden yazın.");
    });

    test("işin adı bilinmezse genel metin görünür", () => {
        render(<KcPage kcContext={mock("login-password.ftl", { auth: { showUsername: true, attemptedUsername: "ada@example.com" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kimliğinizi doğrulayın");
        expect(screen.getByText("Devam etmek için parolanızı yeniden girin.")).toBeTruthy();
    });

    test("gizli kullanıcı adı alanı ve yükleniyor durumu", () => {
        render(<KcPage kcContext={mock("login.ftl", reauth)} />);
        const hidden = form().querySelector('input[autocomplete="username"]') as HTMLInputElement;
        expect(hidden.value).toBe("ada@example.com");
        expect(hidden.hasAttribute("name")).toBe(false);
        type("Parola", "uzun-bir-parola");
        fireEvent.submit(form());
        expectLoading("Denetleniyor…", "Parolanızı denetliyoruz.");
    });

    test("başarılı durum işe göre düğme gösterir", () => {
        window.history.replaceState(null, "", "/?kc_action=UPDATE_EMAIL");
        render(<KcPage kcContext={mock("login.ftl", { ...reauth, message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kimliğiniz doğrulandı");
        expect(screen.getByRole("link", { name: "E-postayı değiştirin" })).toBeTruthy();
    });
});

// AJA-4508 (decision note 0021, P4): the remaining basic pages. Written before the pages.
// Every page runs the infrastructure trace check of P3 (expectNoInfraTrace).
describe("Ekran 7: E-posta doğrulama", () => {
    test("adres yazılır ve yeniden gönderme bağlantısı vardır", () => {
        render(
            <KcPage
                kcContext={mock("login-verify-email.ftl", {
                    user: { email: "ada@example.com" },
                    url: { loginAction: "/login-actions/required-action?execution=VERIFY_EMAIL" },
                    message: { type: "warning", summary: "Hesabınızı kullanmak için e-posta adresinizi doğrulayın." }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("E-posta adresinizi doğrulayın");
        expect(screen.getByText("ada@example.com adresine bir e-posta gönderdik. E-postadaki düğmeye basın.")).toBeTruthy();
        expect(screen.getByRole("status").textContent).toBe("Hesabınızı kullanmak için e-posta adresinizi doğrulayın.");
        expect(screen.getByText("E-posta gelmedi mi?")).toBeTruthy();
        const resend = screen.getByRole("link", { name: "E-postayı yeniden gönderin" });
        expect(resend.getAttribute("href")).toBe("/login-actions/required-action?execution=VERIFY_EMAIL");
        expect(screen.queryByRole("alert")).toBeNull();
        expectNoInfraTrace();
    });

    test("adres bilinmezse genel metin görünür", () => {
        render(<KcPage kcContext={mock("login-verify-email.ftl", { user: undefined })} />);
        expect(screen.getByText("Size bir e-posta gönderdik. E-postadaki düğmeye basın.")).toBeTruthy();
    });

    test("İngilizce metin", () => {
        render(<KcPage kcContext={mock("login-verify-email.ftl", { user: { email: "ada@example.com" } }, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Verify your email address");
        expect(screen.getByRole("link", { name: "Send the email again" })).toBeTruthy();
    });
});

describe("Ekran 8: Süresi dolan sayfa", () => {
    test("iki seçenek tam cümleyle ve doğru adrese gider", () => {
        render(
            <KcPage
                kcContext={mock("login-page-expired.ftl", {
                    url: { loginRestartFlowUrl: "/login-actions/restart?x=1", loginAction: "/login-actions/authenticate?x=2" }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Sayfanın süresi doldu");
        expect(screen.getByText("Bu sayfanın süresi doldu. Ne yapmak istersiniz?")).toBeTruthy();
        expect(screen.getByRole("link", { name: "Baştan başlayın" }).getAttribute("href")).toBe("/login-actions/restart?x=1");
        expect(screen.getByRole("link", { name: "Kaldığınız yerden devam edin" }).getAttribute("href")).toBe("/login-actions/authenticate?x=2");
        expectNoInfraTrace();
    });

    test("İngilizce metin", () => {
        render(<KcPage kcContext={mock("login-page-expired.ftl", {}, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("This page has expired");
        expect(screen.getByRole("link", { name: "Start again" })).toBeTruthy();
        expect(screen.getByRole("link", { name: "Continue where you left off" })).toBeTruthy();
    });
});

describe("Ekran 9: Çıkış", () => {
    const logout = {
        url: { logoutConfirmAction: "/realms/platform/protocol/openid-connect/logout/logout-confirm", resourcesPath: "/resources/abc/login/atonota" },
        realm: { name: "platform" },
        logoutConfirm: { code: "kod-123", skipLink: false },
        client: { baseUrl: "https://app.example.test/" }
    };

    test("üç seçenek ayrı ayrı sorulur, bu oturum formla kapanır (G-163)", () => {
        render(<KcPage kcContext={mock("logout-confirm.ftl", logout)} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Oturumu kapatın");
        expect(screen.getByText("Hangi oturumu kapatmak istiyorsunuz?")).toBeTruthy();
        expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(["Bu oturum", "Başka bir oturum", "Bütün cihazlar"]);
        expect(form().getAttribute("action")).toBe(logout.url.logoutConfirmAction);
        expect(form().getAttribute("method")?.toLowerCase()).toBe("post");
        expect((form().querySelector('input[name="session_code"]') as HTMLInputElement).value).toBe("kod-123");
        expect(submitButton().getAttribute("name")).toBe("confirmLogout");
        expect(submitButton().textContent).toBe("Bu oturumu kapatın");
        // No choice is preselected: there is no radio button and no checked box.
        expect(document.querySelector("input:checked")).toBeNull();
        const devices = "/realms/platform/account/account-security/device-activity";
        expect(screen.getByRole("link", { name: "Başka bir oturumu kapatın" }).getAttribute("href")).toBe(devices);
        expect(screen.getByRole("link", { name: "Bütün cihazlarda oturumu kapatın" }).getAttribute("href")).toBe(devices);
        expect(screen.getByRole("link", { name: "Uygulamaya dönün" }).getAttribute("href")).toBe("https://app.example.test/");
        expectNoInfraTrace();
    });

    test("yükleniyor durumu: düğme kilitlenir", () => {
        render(<KcPage kcContext={mock("logout-confirm.ftl", logout)} />);
        fireEvent.submit(form());
        expectLoading("Oturum kapatılıyor…", "Oturumunuzu kapatıyoruz.");
        expectSecondSubmitBlocked();
    });

    test("skipLink açıksa uygulama bağlantısı görünmez", () => {
        render(<KcPage kcContext={mock("logout-confirm.ftl", { ...logout, logoutConfirm: { code: "k", skipLink: true } })} />);
        expect(screen.queryByRole("link", { name: "Uygulamaya dönün" })).toBeNull();
    });

    test("İngilizce metin", () => {
        render(<KcPage kcContext={mock("logout-confirm.ftl", logout, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Sign out");
        expect(submitButton().textContent).toBe("Sign out of this session");
    });
});

describe("Ekran 10: Hata sayfası", () => {
    test("sunucunun iletisi uyarı olarak görünür ve uygulamaya dönülür", () => {
        render(
            <KcPage
                kcContext={mock("error.ftl", {
                    message: { type: "error", summary: "Bu bağlantı çalışmıyor. Uygulamaya dönüp yeniden deneyin." },
                    client: { baseUrl: "https://app.example.test/" },
                    skipLink: false
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Bir sorun oldu");
        expect(screen.getByRole("alert").textContent).toBe("Bu bağlantı çalışmıyor. Uygulamaya dönüp yeniden deneyin.");
        expect(screen.getByRole("link", { name: "Uygulamaya dönün" }).getAttribute("href")).toBe("https://app.example.test/");
        expectNoInfraTrace();
    });

    test("uygulama adresi yoksa ya da skipLink açıksa bağlantı görünmez", () => {
        render(<KcPage kcContext={mock("error.ftl", { client: { baseUrl: "https://app.example.test/" }, skipLink: true })} />);
        expect(screen.queryByRole("link", { name: "Uygulamaya dönün" })).toBeNull();
        cleanup();
        render(<KcPage kcContext={mock("error.ftl", { client: undefined })} />);
        expect(screen.queryByRole("link", { name: "Uygulamaya dönün" })).toBeNull();
    });

    test("sunucu iletisi HTML olarak işlenmez", () => {
        render(<KcPage kcContext={mock("error.ftl", { message: { type: "error", summary: "<b>x</b>" } })} />);
        expect(screen.getByRole("alert").textContent).toBe("<b>x</b>");
        expect(screen.getByRole("alert").querySelector("b")).toBeNull();
    });

    test("İngilizce metin", () => {
        render(<KcPage kcContext={mock("error.ftl", {}, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Something went wrong");
    });
});

describe("Ekran 11: Bilgi sayfası", () => {
    test("başlık bilinen anahtardan gelir, ileti ve bağlantı görünür", () => {
        render(
            <KcPage
                kcContext={mock("info.ftl", {
                    messageHeader: "emailVerifiedMessageHeader",
                    message: { type: "info", summary: "E-posta adresiniz doğrulandı." },
                    skipLink: false,
                    pageRedirectUri: "https://app.example.test/panel",
                    actionUri: undefined,
                    requiredActions: undefined
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("E-posta adresiniz doğrulandı");
        expect(screen.getByRole("status").textContent).toBe("E-posta adresiniz doğrulandı.");
        expect(screen.getByRole("link", { name: "Uygulamaya dönün" }).getAttribute("href")).toBe("https://app.example.test/panel");
        expectNoInfraTrace();
    });

    test("yapılacak işler ayrı bir liste olarak yazılır, devam bağlantısı işe gider", () => {
        render(
            <KcPage
                kcContext={mock("info.ftl", {
                    messageHeader: undefined,
                    message: { type: "info", summary: "Şu işlemleri yapın:" },
                    requiredActions: ["VERIFY_EMAIL", "UPDATE_PASSWORD", "unknown-action"],
                    skipLink: false,
                    pageRedirectUri: undefined,
                    actionUri: "/login-actions/action-token?key=x"
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Bilgi");
        const items = within(screen.getByRole("list")).getAllByRole("listitem").map((li) => li.textContent);
        expect(items).toEqual(["E-posta adresinizi doğrulayın", "Yeni parola belirleyin", "Hesabınızla ilgili bir işlem"]);
        expect(screen.getByRole("link", { name: "Devam edin" }).getAttribute("href")).toBe("/login-actions/action-token?key=x");
    });

    test("çıkıştan sonra uygulama adresine dönülür, skipLink açıksa bağlantı yoktur", () => {
        render(
            <KcPage
                kcContext={mock("info.ftl", {
                    messageHeader: undefined,
                    message: { type: "success", summary: "Oturumu kapattınız" },
                    skipLink: false,
                    pageRedirectUri: undefined,
                    actionUri: undefined,
                    client: { baseUrl: "https://app.example.test/" }
                })}
            />
        );
        expect(screen.getByRole("link", { name: "Uygulamaya dönün" }).getAttribute("href")).toBe("https://app.example.test/");
        cleanup();
        render(<KcPage kcContext={mock("info.ftl", { skipLink: true, pageRedirectUri: "https://app.example.test/" })} />);
        expect(screen.queryByRole("link", { name: "Uygulamaya dönün" })).toBeNull();
        expect(screen.queryByRole("link", { name: "Devam edin" })).toBeNull();
    });

    test("İngilizce metin", () => {
        render(<KcPage kcContext={mock("info.ftl", { messageHeader: undefined, requiredActions: ["CONFIGURE_TOTP"] }, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Information");
        expect(screen.getByText("Set up the authenticator app")).toBeTruthy();
    });
});

describe("Ortak düzen", () => {
    test("marka küçük i harfiyle ve realm'in görünen adıyla görünür, dil bağlantısı vardır", () => {
        render(<KcPage kcContext={mock("login.ftl")} />);
        expect(document.querySelector("[data-at-brand-mark]")?.textContent).toBe("i");
        expect(screen.getByText("Sample Brand")).toBeTruthy();
        expect(screen.getByRole("link", { name: "English" }).getAttribute("hreflang")).toBe("en");
        expect(document.documentElement.lang).toBe("tr");
        expect(screen.getByRole("main")).toBeTruthy();
    });

    test("marka adı realm'in görünen adından gelir", () => {
        render(<KcPage kcContext={mock("login.ftl", { realm: { displayName: "Other Name" } })} />);
        expect(screen.getByText("Other Name")).toBeTruthy();
        expect(document.title).toBe("Giriş yapın - Other Name");
    });

    test("görünen ad boşsa başlık yalnız ekran adını yazar", () => {
        render(<KcPage kcContext={mock("login.ftl", { realm: { displayName: "" } })} />);
        expect(document.title).toBe("Giriş yapın");
        expect(document.querySelector(".at-brand")?.textContent).toBe("i");
    });
});

describe("P5: Doğrulama kodu kurulumu ve sıfırlama", () => {
    test("kurulum: kare kod ve elle kurulum kipleri, gizli alanlar ve iz denetimi", () => {
        render(<KcPage kcContext={mock("login-config-totp.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Doğrulama uygulamasını kurun");
        const qr = screen.getByRole("img", { name: /Kare kod/i });
        expect(qr.getAttribute("src")).toMatch(/^data:image\/png;base64,/);
        expect(screen.getByRole("link", { name: "Kare kodu okutamıyor musunuz?" })).toBeTruthy();
        expect(screen.getByLabelText("Tek kullanımlık kod", { selector: "input" }).getAttribute("inputmode")).toBe("numeric");
        expect(screen.getByLabelText("Cihaz adı", { selector: "input" }).getAttribute("name")).toBe("userLabel");
        expect((form().elements.namedItem("totpSecret") as HTMLInputElement).value).toBeTruthy();
        expect(screen.getByRole("checkbox", { name: "Öteki cihazlardaki oturumları kapatın" })).toBeTruthy();
        expectNoInfraTrace();

        cleanup();
        render(<KcPage kcContext={mock("login-config-totp.ftl", { mode: "manual" })} />);
        expect(screen.getByText(/KVVF G2BY/)).toBeTruthy();
        expect(screen.getByText(/Zamana bağlı/)).toBeTruthy();
        expect(screen.getByRole("link", { name: "Kare kodu okutmak ister misiniz?" })).toBeTruthy();
        expect((form().elements.namedItem("mode") as HTMLInputElement).value).toBe("manual");
        expectNoInfraTrace();
    });

    test("kurulum: hata, boşluk temizleme, yükleniyor, vazgeçme ve başarılı durum", () => {
        const baseTotp = mock("login-config-totp.ftl").totp;
        render(
            <KcPage
                kcContext={mock("login-config-totp.ftl", {
                    isAppInitiatedAction: true,
                    totp: {
                        ...baseTotp,
                        otpCredentials: [{ id: "1", userLabel: "Telefon" }]
                    }
                })}
            />
        );
        expect(screen.getByRole("button", { name: "Vazgeçin" }).getAttribute("name")).toBe("cancel-aia");
        fireEvent.submit(form());
        expectFieldError("Tek kullanımlık kod", "Kod alanı boş. Uygulamadaki kodu yazın.");
        expectFieldError("Cihaz adı", "Cihaz adı alanı boş. Cihaz adını yazın.");
        type("Tek kullanımlık kod", "482 913");
        type("Cihaz adı", "İş telefonu");
        fireEvent.submit(form());
        expect((form().elements.namedItem("totp") as HTMLInputElement).value).toBe("482913");
        expectLoading("Kaydediliyor…", "Kodu denetliyoruz.");

        cleanup();
        render(<KcPage kcContext={mock("login-config-totp.ftl", { messagesPerField: fieldErrors({ totp: "Invalid authenticator code." }) })} />);
        expectFieldError("Tek kullanımlık kod", "Kod yanlış ya da süresi doldu. Uygulamadaki yeni kodu yazın.");

        cleanup();
        render(<KcPage kcContext={mock("login-config-totp.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Doğrulama uygulaması kuruldu");
    });

    test("sıfırlama: kayıtlı cihaz seçimi ve dört durum", () => {
        render(<KcPage kcContext={mock("login-reset-otp.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Doğrulama cihazını seçin");
        const second = screen.getByRole("radio", { name: "OTP Device 2" }) as HTMLInputElement;
        expect(second.checked).toBe(true);
        expect(second.name).toBe("selectedCredentialId");
        expectNoInfraTrace();
        fireEvent.submit(form());
        expectLoading("Kaydediliyor…", "Seçiminizi kaydediyoruz.");
        cleanup();
        render(<KcPage kcContext={mock("login-reset-otp.ftl", { message: { type: "error", summary: "Cihaz seçilemedi." } })} />);
        expect(screen.getByRole("alert").textContent).toContain("Cihaz seçilemedi.");
        cleanup();
        render(<KcPage kcContext={mock("login-reset-otp.ftl", { message: { type: "success", summary: "ok" } })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Doğrulama cihazı seçildi");
    });
});

describe("P5: Kurtarma kodu kurulumu ve girişi", () => {
    const twelveCodes = {
        recoveryAuthnCodesConfigBean: {
            generatedRecoveryAuthnCodesList: ["123456789012", "987654321098"],
            generatedRecoveryAuthnCodesAsString: "123456789012,987654321098",
            generatedAt: 1764672000000
        }
    };

    test("kurulum: uyarı başlık sırası, biçimli kodlar, onay kutusu ve kopyalama", () => {
        render(<KcPage kcContext={mock("login-recovery-authn-code-config.ftl", { ...twelveCodes, isAppInitiatedAction: true })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kurtarma kodlarınız");
        expect(screen.getByRole("heading", { level: 2 }).textContent).toContain("Bu kodları bir daha göremezsiniz.");
        expect(screen.getByText("1234-5678-9012")).toBeTruthy();
        expect(screen.getByText("9876-5432-1098")).toBeTruthy();
        for (const label of ["Yazdırın", "İndirin", "Kopyalayın", "Kurulumu tamamlayın", "Kurulumdan vazgeçin"]) {
            expect(screen.getByRole("button", { name: label })).toBeTruthy();
        }
        expect((form().elements.namedItem("generatedRecoveryAuthnCodes") as HTMLInputElement).value).toBe("123456789012,987654321098");
        expectNoInfraTrace();

        // Submitting before confirming keeps the user on screen and announces the required confirmation.
        fireEvent.submit(form());
        expect(screen.getByRole("alert").textContent).toContain("Devam etmek için kodları güvenli bir yere kaydettiğinizi onaylayın.");
        expect(submitButton().getAttribute("aria-busy")).not.toBe("true");

        fireEvent.click(screen.getByRole("button", { name: "Kopyalayın" }));
        expect(screen.getByRole("status").textContent).toContain("Kodlar panoya kopyalandı.");

        fireEvent.click(screen.getByRole("checkbox", { name: "Kodları güvenli bir yere kaydettim" }));
        fireEvent.submit(form());
        expectLoading("Kaydediliyor…", "Kurtarma kodlarınızı kaydediyoruz.");
    });

    test("giriş: kod numarası, tire temizleme, hata ve başka yol", () => {
        render(
            <KcPage
                kcContext={mock("login-recovery-authn-code-input.ftl", {
                    recoveryAuthnCodesInputBean: { codeNumber: 3 },
                    auth: { showTryAnotherWayLink: true }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kurtarma kodunu yazın");
        expect(screen.getByText(/3\. kodu yazın/)).toBeTruthy();
        expect(screen.getByRole("button", { name: "Başka bir yolla giriş yapın" })).toBeTruthy();
        expectNoInfraTrace();

        fireEvent.submit(form());
        expectFieldError(/Kurtarma kodu/, "Kurtarma kodu alanı boş. Kaydettiğiniz kodu yazın.");

        type(/Kurtarma kodu/, "1234-5678-9012");
        fireEvent.submit(form());
        expect((form().elements.namedItem("recoveryCodeInput") as HTMLInputElement).value).toBe("123456789012");
        expectLoading("Doğrulanıyor…", "Kurtarma kodunu denetliyoruz.");

        cleanup();
        render(
            <KcPage
                kcContext={mock("login-recovery-authn-code-input.ftl", {
                    messagesPerField: fieldErrors({ recoveryCodeInput: "Invalid recovery authentication code" })
                })}
            />
        );
        expectFieldError(/Kurtarma kodu/, "Kurtarma kodu yanlış. Kaydettiğiniz başka bir kodu yazın.");
    });
});

describe("P5: Giriş yolu seçimi", () => {
    test("yöntem anahtarları yalın Türkçeye çevrilir ve gerçek gönder düğmesi olur", () => {
        render(
            <KcPage
                kcContext={mock("select-authenticator.ftl", {
                    auth: {
                        authenticationSelections: [
                            { authExecId: "exec-otp", displayName: "otp-display-name", helpText: "otp-help-text" },
                            { authExecId: "exec-passkey", displayName: "webauthn-passwordless-display-name", helpText: "webauthn-passwordless-help-text" },
                            { authExecId: "exec-custom", displayName: "${custom-keycloak-step-display-name}", helpText: "${custom-step-help-text}" }
                        ]
                    }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Giriş yolunu seçin");
        const otpBtn = screen.getByRole("button", { name: /Doğrulama uygulaması/ });
        expect(otpBtn.getAttribute("type")).toBe("submit");
        expect(otpBtn.getAttribute("name")).toBe("authenticationExecution");
        expect(otpBtn.getAttribute("value")).toBe("exec-otp");
        expect(screen.getByRole("button", { name: /Geçiş anahtarı/ }).getAttribute("value")).toBe("exec-passkey");
        expect(document.body.textContent).not.toMatch(/\$\{|display-name|help-text/);
        expectNoInfraTrace();

        fireEvent.submit(form());
        expect(screen.getByRole("status").textContent).toContain("Bilgilerinizi denetliyoruz.");
    });
});

describe("P5: Geçiş anahtarı ekranları", () => {
    const originalPublicKey = window.PublicKeyCredential;
    const originalCredentials = navigator.credentials;

    afterEach(() => {
        Object.defineProperty(window, "PublicKeyCredential", { value: originalPublicKey, configurable: true, writable: true });
        Object.defineProperty(navigator, "credentials", { value: originalCredentials, configurable: true });
    });

    test("giriş: kayıtlı geçiş anahtarları listelenir ve tarayıcı doğrulaması formu doldurur", async () => {
        const getCalls: unknown[] = [];
        Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true, writable: true });
        Object.defineProperty(navigator, "credentials", {
            configurable: true,
            value: {
                get: async (opts: unknown) => {
                    getCalls.push(opts);
                    return {
                        id: "cred-1",
                        rawId: new Uint8Array([1, 2, 3]).buffer,
                        response: {
                            clientDataJSON: new Uint8Array([4, 5]).buffer,
                            authenticatorData: new Uint8Array([6, 7]).buffer,
                            signature: new Uint8Array([8, 9]).buffer,
                            userHandle: new Uint8Array([10]).buffer
                        }
                    };
                }
            }
        });

        render(
            <KcPage
                kcContext={mock("webauthn-authenticate.ftl", {
                    challenge: "YWJjZA",
                    rpId: "example.com",
                    userVerification: "preferred",
                    isUserIdentified: "true",
                    shouldDisplayAuthenticators: true,
                    authenticators: {
                        authenticators: [
                            { credentialId: "Y3JlZC0x", label: "Dizüstü bilgisayar", createdAt: "2026-12-01", transports: { iconClass: "kcWebAuthnDefaultIcon" } }
                        ]
                    },
                    auth: { showTryAnotherWayLink: true }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Geçiş anahtarıyla giriş yapın");
        expect(screen.getByText("Dizüstü bilgisayar")).toBeTruthy();
        expect(screen.getByRole("button", { name: "Başka bir yolla giriş yapın" })).toBeTruthy();
        expectNoInfraTrace();

        let submitted = false;
        form().addEventListener("submit", (e) => {
            if ((form().elements.namedItem("clientDataJSON") as HTMLInputElement).value) {
                e.preventDefault();
                submitted = true;
            }
        });

        fireEvent.submit(form());
        await viWait(() => expect(submitted).toBe(true));
        expect(getCalls).toHaveLength(1);
        expect((form().elements.namedItem("credentialId") as HTMLInputElement).value).toBe("cred-1");
        expect((form().elements.namedItem("signature") as HTMLInputElement).value).toBe("CAk");
    });

    test("kayıt: anahtar adı alanı, algoritma dönüşümü ve tarayıcı kaydı", async () => {
        let createdPublicKey: PublicKeyCredentialCreationOptions | undefined;
        Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true, writable: true });
        Object.defineProperty(navigator, "credentials", {
            configurable: true,
            value: {
                create: async (opts: { publicKey: PublicKeyCredentialCreationOptions }) => {
                    createdPublicKey = opts.publicKey;
                    return {
                        id: "new-cred",
                        rawId: new Uint8Array([11, 12]).buffer,
                        authenticatorAttachment: "platform",
                        response: {
                            clientDataJSON: new Uint8Array([1, 2]).buffer,
                            attestationObject: new Uint8Array([3, 4]).buffer,
                            getTransports: () => ["internal"]
                        }
                    };
                }
            }
        });

        render(<KcPage kcContext={mock("webauthn-register.ftl", { challenge: "YWJjZA", userid: "dXNlcg" })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Geçiş anahtarı ekleyin");
        expect(screen.getByText(/Geçiş anahtarı parolanın yerini tutar/)).toBeTruthy();
        const labelInput = screen.getByLabelText("Geçiş anahtarı adı", { selector: "input" }) as HTMLInputElement;
        expect(labelInput.value).toBe("Geçiş anahtarım");
        expect(screen.getByRole("button", { name: "Vazgeçin" }).getAttribute("name")).toBe("cancel-aia");
        expectNoInfraTrace();

        let submitted = false;
        form().addEventListener("submit", (e) => {
            if ((form().elements.namedItem("attestationObject") as HTMLInputElement).value) {
                e.preventDefault();
                submitted = true;
            }
        });

        fireEvent.submit(form());
        await viWait(() => expect(submitted).toBe(true));
        expect(createdPublicKey?.pubKeyCredParams[0]?.alg).toBe(-7);
        expect((form().elements.namedItem("publicKeyCredentialId") as HTMLInputElement).value).toBe("Cww");
        expect((form().elements.namedItem("transports") as HTMLInputElement).value).toBe("internal");
        expect((form().elements.namedItem("authenticatorLabel") as HTMLInputElement).value).toBe("Geçiş anahtarım");
    });

    test("hata ve koşullu geçiş anahtarı ekranları altyapı izi taşımaz", () => {
        render(
            <KcPage
                kcContext={mock("webauthn-error.ftl", {
                    execution: "exec-99",
                    isAppInitiatedAction: true,
                    message: { type: "error", summary: "Geçiş anahtarı işlemi tamamlanmadı." }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Geçiş anahtarı çalışmadı");
        expect(screen.getByRole("alert").textContent).toContain("Geçiş anahtarı işlemi tamamlanmadı.");
        expect((form().elements.namedItem("authenticationExecution") as HTMLInputElement).value).toBe("exec-99");
        expect((form().elements.namedItem("isSetRetry") as HTMLInputElement).value).toBe("retry");
        expect(screen.getByRole("button", { name: "Yeniden deneyin" })).toBeTruthy();
        expect(screen.getByRole("button", { name: "Vazgeçin" }).getAttribute("name")).toBe("cancel-aia");
        expectNoInfraTrace();

        cleanup();
        render(<KcPage kcContext={mock("login-passkeys-conditional-authenticate.ftl", { challenge: "YWJjZA" })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Geçiş anahtarıyla giriş yapın");
        expect(screen.getByRole("button", { name: "Geçiş anahtarıyla giriş yapın" })).toBeTruthy();
        expectNoInfraTrace();
    });
});

describe("P5: Hesap bağlama ekranları", () => {
    test("bağlama onayı, üzerine yazma, e-posta onayı ve bağlama işlemi", () => {
        render(<KcPage kcContext={mock("login-idp-link-confirm.ftl", { idpAlias: "Kurumsal Kimlik" })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Hesabınızı bağlayın");
        expect(screen.getByRole("button", { name: "Kurumsal Kimlik hesabını bağlayın" }).getAttribute("value")).toBe("linkAccount");
        expect(screen.getByRole("button", { name: "Bilgileri gözden geçirin" }).getAttribute("value")).toBe("updateProfile");
        expectNoInfraTrace();

        cleanup();
        render(<KcPage kcContext={mock("login-idp-link-confirm-override.ftl", { idpDisplayName: "Kurumsal Kimlik" })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Bağlı hesabı değiştirin");
        expect(screen.getByRole("button", { name: "Kurumsal Kimlik bağlantısını değiştirin" }).getAttribute("value")).toBe("confirmOverride");
        expect(screen.getByRole("link", { name: "Giriş ekranına dönün" })).toBeTruthy();
        expectNoInfraTrace();

        cleanup();
        render(
            <KcPage
                kcContext={mock("login-idp-link-email.ftl", {
                    idpAlias: "Kurumsal Kimlik",
                    brokerContext: { username: "ada@example.com" }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Hesap bağlantısını e-postadan onaylayın");
        expect(screen.getByText(/ada@example\.com/)).toBeTruthy();
        expect(screen.getByRole("link", { name: "Devam edin" })).toBeTruthy();
        expect(screen.getByRole("link", { name: "E-postayı yeniden gönderin" })).toBeTruthy();
        expectNoInfraTrace();

        cleanup();
        render(<KcPage kcContext={mock("link-idp-action.ftl", { idpDisplayName: "Kurumsal Kimlik" })} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kurumsal Kimlik hesabını bağlayın");
        expect(screen.getByRole("button", { name: "Devam edin" }).getAttribute("name")).toBe("continue");
        expect(screen.getByRole("button", { name: "Vazgeçin" }).getAttribute("name")).toBe("cancel-aia");
        expectNoInfraTrace();
    });

    test("ilk girişte profil gözden geçirme ekranı", () => {
        render(<KcPage kcContext={mock("idp-review-user-profile.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Bilgilerinizi kontrol edin");
        expect(screen.getByLabelText("Ad", { selector: "input" })).toBeTruthy();
        expect(screen.getByLabelText("Soyad", { selector: "input" })).toBeTruthy();
        expect(screen.getByLabelText("E-posta", { selector: "input" })).toBeTruthy();
        expectNoInfraTrace();
    });
});

describe("P5: Kullanım koşulları", () => {
    test("koşul metni düz yazı olarak çizilir, kabul ve vazgeç düğmeleri çalışır", () => {
        render(
            <KcPage
                kcContext={mock("terms.ftl", {
                    __localizationRealmOverridesTermsText: "<b>Ham etiket</b> yürütülmez."
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kullanım koşulları");
        expect(document.querySelector(".at-terms b")).toBeNull();
        expect(screen.getByText("<b>Ham etiket</b> yürütülmez.")).toBeTruthy();
        expect(screen.getByRole("button", { name: "Kabul edin" }).getAttribute("name")).toBe("accept");
        expect(screen.getByRole("button", { name: "Vazgeçin" }).getAttribute("name")).toBe("cancel");
        expectNoInfraTrace();

        fireEvent.submit(form());
        expectLoading("Kaydediliyor…", "Onayınızı kaydediyoruz.");
    });
});

describe("P5: Profil güncelleme", () => {
    test("select alanı işletim sistemi açılır listesi yerine radyo seçenekleriyle çizilir", () => {
        render(
            <KcPage
                kcContext={mock("login-update-profile.ftl", {
                    isAppInitiatedAction: true,
                    profile: {
                        attributesByName: {
                            firstName: { name: "firstName", displayName: "${firstName}", required: true, readOnly: false, value: "Ada", annotations: {}, validators: {} },
                            lastName: { name: "lastName", displayName: "${lastName}", required: true, readOnly: false, value: "", annotations: {}, validators: {} },
                            email: { name: "email", displayName: "${email}", required: true, readOnly: false, value: "ada@example.com", annotations: {}, validators: {} },
                            city: {
                                name: "city",
                                displayName: "Şehir",
                                required: false,
                                readOnly: false,
                                value: "Ankara",
                                annotations: { inputType: "select" },
                                validators: { options: { options: ["Adana", "Ankara", "İstanbul"] } }
                            }
                        }
                    }
                })}
            />
        );
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Hesap bilgilerinizi güncelleyin");
        expect(screen.getByText("Devam etmek için hesap bilgilerinizi güncelleyin.")).toBeTruthy();
        expect(document.querySelectorAll("select")).toHaveLength(0);
        expect((screen.getByRole("radio", { name: "Ankara" }) as HTMLInputElement).checked).toBe(true);
        expectNoInfraTrace();

        fireEvent.submit(form());
        expectFieldError("Soyad", "Soyad alanı boş. Soyadınızı yazın.");

        type("Soyad", "Kaya");
        fireEvent.submit(form());
        expectLoading("Kaydediliyor…", "Bilgilerinizi kaydediyoruz.");
    });
});

describe("P5: Kuruluş seçimi", () => {
    test("kuruluşlar kc.org parametresiyle gönderilir, İngilizce ve iz denetimi geçer", () => {
        render(<KcPage kcContext={mock("select-organization.ftl")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Kuruluşunuzu seçin");
        const acme = screen.getByRole("button", { name: "Acme Incorporated" });
        expect(acme.getAttribute("type")).toBe("submit");
        expect(acme.getAttribute("name")).toBe("kc.org");
        expect(acme.getAttribute("value")).toBe("acme-inc");
        // Falls back to alias when name is omitted.
        expect(screen.getByRole("button", { name: "shared-services" }).getAttribute("value")).toBe("shared-services");
        expectNoInfraTrace();

        fireEvent.submit(form());
        expect(screen.getByRole("status").textContent).toContain("Seçiminizi kaydediyoruz.");

        cleanup();
        render(<KcPage kcContext={mock("select-organization.ftl", {}, "en")} />);
        expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Choose your organization");
    });
});

async function viWait(assertion: () => void) {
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
