# The trial environment only: the tenant image plus Suite as modules of the core
# (docs/decisions/0055-suite-modules-trial.md). deploy/bin/build-release never builds it, so no
# release image carries Suite.
#   docker build -f deploy/images/suite-trial.Dockerfile --build-arg TENANT_IMAGE=<tenant image> .
ARG TENANT_IMAGE
FROM ${TENANT_IMAGE}
# Suite is a separate app at a pinned commit, AGPL-3.0. Its built pages come from its own release.
ARG SUITE_COMMIT=66a0209221d1eaee26042cdaadda8d26ff3a6f1a
ARG SUITE_ASSETS_SHA256=057d509659c03655eca56f9ef1544c2682039053c6eb49aefa9dd444d9ea1d6b
# Suite needs a few parts of Frappe 17. They come from this commit, see add_frappe_parts.py.
ARG FRAPPE17_COMMIT=bf9b89cdc325c546b08fba12b5ff0ba2cd2447f6
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg git patch \
    && rm -rf /var/lib/apt/lists/*
USER frappe
WORKDIR /home/frappe/frappe-bench
COPY --chown=1000:0 deploy/images/add_frappe_parts.py /tmp/add_frappe_parts.py
COPY --chown=1000:0 apps/suite_modules apps/suite_modules
RUN set -eu; \
    fetch() { \
        git init -q "$1"; \
        git -C "$1" fetch -q --depth 1 "https://github.com/frappe/$2.git" "$3"; \
        git -C "$1" checkout -q FETCH_HEAD; \
        test "$(git -C "$1" rev-parse HEAD)" = "$3"; \
    }; \
    fetch apps/suite suite "$SUITE_COMMIT"; \
    fetch /tmp/frappe17 frappe "$FRAPPE17_COMMIT"; \
    python3 /tmp/add_frappe_parts.py apps/frappe /tmp/frappe17; \
    curl -fsSL -o /tmp/suite-assets.tar.gz \
        "https://github.com/frappe/suite/releases/download/assets-develop/suite-$SUITE_COMMIT.tar.gz"; \
    echo "$SUITE_ASSETS_SHA256  /tmp/suite-assets.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/suite-assets.tar.gz -C apps/suite; \
    for item in apps/suite_modules/suite-patches/*.patch; do patch -d apps/suite -p1 --fuzz=0 < "$item"; done; \
    rm -rf /tmp/frappe17 /tmp/suite-assets.tar.gz
# The order decides which app answers a request first: the core, the bridge, then Suite.
RUN uv pip install --python env/bin/python -e apps/suite \
    && uv pip install --python env/bin/python --no-deps -e apps/suite_modules \
    && uv pip check --python env/bin/python \
    && printf '\nsuite_modules\nsuite\n' >> sites/apps.txt \
    && ln -sfn "$PWD/apps/suite/suite/public" assets/suite \
    && ln -sfn "$PWD/apps/suite_modules/suite_modules/public" assets/suite_modules
