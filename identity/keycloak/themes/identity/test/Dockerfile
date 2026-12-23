# Theme test image. Owned by the kimlik-tema work stream. Used for local testing only.
# Colima's factory profile does not mount the repository folder into the virtual machine.
# So the theme and the test realm are copied into the image. Keycloak's own code is unchanged.

ARG MAVEN_IMAGE=maven:3.9.16-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320
ARG NODE_IMAGE=node:22.23.4-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d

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

# Stage 2c: the new login theme (step P3 of decision note 0021, AJA-4507). The steps are the same as the
# theme-build stage of identity/keycloak/Dockerfile. The sources come from the named build context
# "keycloakify" (compose.yaml). Only the .jar archive enters the final image.
# The realm selects the theme with IDENTITY_LOGIN_THEME. Both themes are in every test image.
FROM ${NODE_IMAGE} AS node-runtime

FROM ${MAVEN_IMAGE} AS new-theme
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
WORKDIR /theme
COPY --from=keycloakify package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY --from=keycloakify . ./
RUN npm run build-keycloak-theme

# Stage 3: Keycloak with the themes, the provider and the test realm.
FROM keycloak
COPY --from=provider --chown=1000:0 /out/account-deletion-link-provider.jar /opt/keycloak/providers/account-deletion-link-provider.jar
COPY --from=new-theme --chown=1000:0 /theme/dist_keycloak/keycloak-theme-atonota.jar /opt/keycloak/providers/keycloak-theme-atonota.jar
COPY --chown=1000:0 login /opt/keycloak/themes/identity/login
COPY --from=login-style --chown=1000:0 /out/ /opt/keycloak/themes/identity/login/resources/
# AJA-4511: the email theme source sits in the Keycloakify folder. compose.yaml passes it as the "email" context.
COPY --from=email --chown=1000:0 . /opt/keycloak/themes/identity/email
COPY --chown=1000:0 account /opt/keycloak/themes/identity/account
COPY --chown=1000:0 common /opt/keycloak/themes/identity/common
COPY --chown=1000:0 test/realm/theme-test-realm.json /opt/keycloak/data/import/theme-test-realm.json
