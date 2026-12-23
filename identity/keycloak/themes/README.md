# Temalar

Bu klasördeki her alt klasör Keycloak imajına `/opt/keycloak/themes/` altına kopyalanır. Kopyalamayı `../Dockerfile` yapar.

- `identity/` klasörü kimlik-tema işinindir. Giriş teması `identity/login` klasöründedir.
- E-posta teması artık bu klasörde değildir. Tema `../keycloakify/src/email` klasöründedir ve Keycloakify arşivine girer (AJA-4511).
- `identity/test/` klasörü imaja girmez. Dışarıda bırakma kuralı `../.dockerignore` dosyasındadır.
- Bu klasördeki `.md` dosyaları imaja girmez. Keycloak yalnız klasörleri tema sayar.
