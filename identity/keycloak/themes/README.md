# Temalar

Bu klasördeki her alt klasör Keycloak imajına `/opt/keycloak/themes/` altına kopyalanır. Kopyalamayı `../Dockerfile` yapar.

- `identity/` klasörü kimlik-tema işinindir. Giriş teması `identity/login`, e-posta teması `identity/email` klasöründedir.
- `identity/test/` klasörü imaja girmez. Dışarıda bırakma kuralı `../.dockerignore` dosyasındadır.
- Bu klasördeki `.md` dosyaları imaja girmez. Keycloak yalnız klasörleri tema sayar.
