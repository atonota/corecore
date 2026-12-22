# Tema deneme imajı. Sahibi kimlik-tema işidir. Yalnız yerel denemede kullanılır.
# Colima'nın factory profili depo klasörünü sanal makineye bağlamaz.
# Bu yüzden tema ve deneme realm'i imaja kopyalanır. Keycloak'ın kendi kodu değişmez.

# Stage 1: the stock Keycloak image, pinned by digest. Its jars are the compile-time classpath of the provider.
FROM quay.io/keycloak/keycloak:26.8.2@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3 AS keycloak

# Stage 2: builds the account console provider with a plain JDK. The step itself is account-provider/build.sh.
# The image is pinned by digest (JDK 21.0.13).
FROM eclipse-temurin:21-jdk@sha256:8ad118b146aa92da815b576441acd6b42b38236797ad0b6edc8c200b85bb0734 AS provider
COPY --from=keycloak /opt/keycloak/lib/lib /keycloak-lib
COPY account-provider /provider
# The build step lives in one script. Other images call the same script.
RUN /provider/build.sh /keycloak-lib /provider/src /out

# Stage 2b: the base style of the login theme (AJA-5436, white label). The step itself is login-style/build.sh.
FROM eclipse-temurin:21-jdk@sha256:8ad118b146aa92da815b576441acd6b42b38236797ad0b6edc8c200b85bb0734 AS login-style
COPY --from=keycloak /opt/keycloak/lib/lib/main/org.keycloak.keycloak-themes-*.jar /theme-jars/
COPY login-style /login-style
RUN /login-style/build.sh /theme-jars /out

# Stage 3: Keycloak with the themes, the provider and the test realm.
FROM keycloak
COPY --from=provider --chown=1000:0 /out/account-deletion-link-provider.jar /opt/keycloak/providers/account-deletion-link-provider.jar
COPY --chown=1000:0 login /opt/keycloak/themes/identity/login
COPY --from=login-style --chown=1000:0 /out/ /opt/keycloak/themes/identity/login/resources/
# AJA-4511: the email theme source sits in the Keycloakify folder. compose.yaml passes it as the "email" context.
COPY --from=email --chown=1000:0 . /opt/keycloak/themes/identity/email
COPY --chown=1000:0 account /opt/keycloak/themes/identity/account
COPY --chown=1000:0 common /opt/keycloak/themes/identity/common
COPY --chown=1000:0 test/realm/theme-test-realm.json /opt/keycloak/data/import/theme-test-realm.json
