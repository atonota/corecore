# Atonota Keycloak image. Owned by the kimlik-realm work stream.
# The realm file and the password list are copied into the image. So the container
# does not need access to a host folder. Colima profiles do not mount every folder.
# Keycloak's own code is unchanged. Only data files are added.
# Versions are written once here (standard H-7). event-listener/pom.xml carries the same Keycloak
# version as its default for builds outside Docker; a test keeps the two equal.
ARG KEYCLOAK_VERSION=26.8.2
ARG MAVEN_IMAGE=maven:3.9.16-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320
ARG NODE_IMAGE=node:22.23.4-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d

# Magic link extension (docs/decisions/0003-keycloak-extensions.md): built from a pinned source commit
# against the running Keycloak version. No release jar exists upstream.
# BORC(mvp): the extension targets Keycloak 26.1.4 and is built here against KEYCLOAK_VERSION. It uses
# Keycloak internals. Owner: kimlik-realm. Closes when upstream publishes a release for the running
# Keycloak line, or when every Keycloak upgrade re-runs tests/test_magic_link.py (debt note in 0003).
FROM ${MAVEN_IMAGE} AS magiclink-build
ARG KEYCLOAK_VERSION
ARG MAGICLINK_COMMIT=7b4ee949a39a7ee953987162479ae1da2c57c3cb
ADD --checksum=sha256:fbcf7ec1ce2343d60c79ccdc4bb287e0ecb62b9f82eab181599c27faa8611792 \
    https://github.com/cloudflightio/keycloak-magic-link/archive/${MAGICLINK_COMMIT}.tar.gz /tmp/magiclink.tar.gz
WORKDIR /build
RUN tar -xzf /tmp/magiclink.tar.gz --strip-components=1
# G-162: our changed files go over the pinned source (magic-link-fork/NOTICE). The archive stays pinned.
COPY magic-link-fork/src/ /build/keycloak-magic-link/src/
RUN cd keycloak-magic-link \
    && mvn -q -B -DskipTests -Dkeycloak.version=${KEYCLOAK_VERSION} package \
    && cp target/keycloak-magic-link-*.jar /build/keycloak-magic-link.jar

# Event listener (docs/decisions/0003-keycloak-extensions.md, decision D-10 option 1): a fork of
# sashyo/keycloak-webhook-listener kept in event-listener/. The JUnit tests run here and gate the image.
FROM ${MAVEN_IMAGE} AS event-listener-build
ARG KEYCLOAK_VERSION
WORKDIR /build
COPY event-listener/ /build/
RUN --mount=type=cache,target=/root/.m2 mvn -q -B -Dkeycloak.version=${KEYCLOAK_VERSION} package \
    && cp target/keycloak-webhook-listener-*.jar /build/keycloak-webhook-listener.jar

FROM quay.io/keycloak/keycloak:${KEYCLOAK_VERSION} AS keycloak-base

# Login theme, step P2 of decision note 0021 "keycloakify-login-screens". The note lives in the
# frappesetup repository, not in this one. Node, Maven and JDK 21 exist only in this build stage.
# Only the .jar archive enters the final image. Keycloak builds nothing while it runs.
FROM ${NODE_IMAGE} AS node-runtime

FROM ${MAVEN_IMAGE} AS theme-build
# Maven Central answers 429 to busy build hosts. Maven reads Google's mirror of Maven Central
# (keycloakify/maven-settings.xml), checks every checksum, and waits and tries again up to ten times.
ENV MAVEN_ARGS="--settings /theme/maven-settings.xml -C -Daether.connector.http.retryHandler.count=10 -Daether.connector.http.retryHandler.interval=10000 -Daether.connector.http.retryHandler.intervalMax=60000 -Daether.connector.http.retryHandler.serviceUnavailable=429,503"
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
WORKDIR /theme
COPY keycloakify/package.json keycloakify/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY keycloakify/ ./
# The archive is built. The Java class test (G-152) reads it and can stop the build.
# No dependency scan here: this step is a cached layer, so the scan would not run again while the
# theme files stay the same. bin/check-theme-image.sh runs it in a container on every check.
RUN npm run build-keycloak-theme && npm test

# The account theme selects this provider. Compile it with the same Keycloak jars the server uses.
FROM ${MAVEN_IMAGE} AS account-provider-build
COPY --from=keycloak-base /opt/keycloak/lib/lib /keycloak-lib
COPY themes/identity/account-provider /provider
RUN /provider/build.sh /keycloak-lib /provider/src /out

# Base style of the login theme (AJA-5436, white label). Built from the jars of the same server image.
FROM ${MAVEN_IMAGE} AS login-style-build
COPY --from=keycloak-base /opt/keycloak/lib/lib/main/org.keycloak.keycloak-themes-*.jar /theme-jars/
COPY themes/identity/login-style /login-style
RUN /login-style/build.sh /theme-jars /out

FROM keycloak-base AS prod
COPY --from=theme-build --chown=1000:0 /theme/dist_keycloak/keycloak-theme-atonota.jar /opt/keycloak/providers/keycloak-theme-atonota.jar
COPY --from=account-provider-build --chown=1000:0 /out/account-deletion-link-provider.jar /opt/keycloak/providers/account-deletion-link-provider.jar
COPY --from=event-listener-build --chown=1000:0 /build/keycloak-webhook-listener.jar /opt/keycloak/providers/keycloak-webhook-listener-identity-sync.jar
COPY --from=magiclink-build --chown=1000:0 /build/keycloak-magic-link.jar /opt/keycloak/providers/keycloak-magic-link-7b4ee94.jar
# Extension (docs/decisions/0003-keycloak-extensions.md). The version and SHA-256 digest are pinned.
ADD --checksum=sha256:4091dee2a1ec9e0771bef4bd46005197d86b0a2b1f25198c41738476b1d102bb --chown=1000:0 \
    https://github.com/klausbetz/apple-identity-provider-keycloak/releases/download/1.17.0/apple-identity-provider-1.17.0.jar \
    /opt/keycloak/providers/apple-identity-provider-1.17.0.jar
# Default configuration: the magic link side doors are off (merge review E1).
COPY --chown=1000:0 conf/keycloak.conf /opt/keycloak/conf/keycloak.conf
COPY --chown=1000:0 realm/platform-realm.json /opt/keycloak/data/import/platform-realm.json
COPY --chown=1000:0 realm/password-blacklists/common-passwords.txt /opt/keycloak/data/password-blacklists/common-passwords.txt
# Themes (themes/README.md). The identity theme belongs to the kimlik-tema work stream. The test folder is excluded by .dockerignore.
COPY --chown=1000:0 themes/ /opt/keycloak/themes/
# Existing realms can still request the previous theme until their next configuration import.
COPY --chown=1000:0 keycloakify/src/email/ /opt/keycloak/themes/identity/email/
COPY --from=login-style-build --chown=1000:0 /out/ /opt/keycloak/themes/identity/login/resources/

# The development target also carries sample users. The production image is taken from the prod target.
FROM prod AS dev
COPY --chown=1000:0 realm/dev-users/platform-users-0.json /opt/keycloak/data/import/platform-users-0.json
# Plain HTTP for events only to the listed development hosts (contract section 11). Not in prod.
COPY --chown=1000:0 conf/webhook-plain-http-hosts.txt /opt/keycloak/conf/webhook-plain-http-hosts.txt

# Development-only receiver for the event listener tests (tests/test_event_listener.py). Not part of prod.
FROM ${MAVEN_IMAGE} AS event-sink
WORKDIR /sink
COPY event-sink/EventSink.java /sink/EventSink.java
USER 1000
CMD ["java", "/sink/EventSink.java"]
