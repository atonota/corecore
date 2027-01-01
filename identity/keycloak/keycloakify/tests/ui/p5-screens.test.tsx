// SPDX-License-Identifier: MIT
// AJA-6228: P5 sign-in screens (second factor, passkeys, account linking, terms, profile, organization).
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import KcPage from "../../src/login/KcPage";
import { fieldErrors, mock } from "../../dev/mock";
import {
    resetScreenState,
    form,
    submitButton,
    type,
    expectNoInfraTrace,
    expectFieldError,
    expectLoading,
    viWait,
} from "./screen-helpers";

beforeEach(resetScreenState);
afterEach(cleanup);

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
