# The trial environment only: the tenant image plus Helpdesk and Telephony (CC-P385,
# docs/decisions/0048-helpdesk-telephony-trial.md), Raven (CC-P439, docs/decisions/0049-raven-trial.md),
# Frappe Wiki (CC-P444, docs/decisions/0050-frappe-wiki.md), Frappe Suite (CC-P399,
# docs/decisions/0053-suite-trial.md) and Insights (CC-P434, docs/decisions/0052-insights-trial.md).
# deploy/parity/parity.py builds it on top of the tenant image.
# deploy/bin/build-release never builds it, so no release image carries these apps.
#   docker build -f deploy/images/tenant-trial.Dockerfile --build-arg TENANT_IMAGE=<tenant image> .
ARG TENANT_IMAGE
FROM ${TENANT_IMAGE} AS trial
# Separate apps from their own repositories at pinned commits. AGPL-3.0; their code is not changed
# or copied into our apps. Helpdesk requires Frappe >=16.68,<17 and Telephony.
ARG HELPDESK_TAG=v16.4.0
ARG HELPDESK_COMMIT=251c77ee432d943c5bba371a517c7b3c858e8346
ARG TELEPHONY_COMMIT=ce3eed5283b4145c4d9fd9e79f3fc24aff0a5896
# Raven v3.3.0 requires Frappe >=15.111.0,<=17.0.0-dev. AGPL-3.0, https://github.com/frappe/raven.
ARG RAVEN_TAG=v3.3.0
ARG RAVEN_COMMIT=a3ff80b9421f537352d93373dc04c3056ef73871
# Wiki v3.7.0 requires Frappe >=15.0.0,<=17.0.0-dev. MIT, https://github.com/frappe/wiki.
ARG WIKI_TAG=v3.7.0
ARG WIKI_COMMIT=4ddc7dc06fcc4585eb293f5d3a5932abe43ab35c
# Suite requires Frappe >=16.62.0,<18.0.0. AGPL-3.0, https://github.com/frappe/suite.
ARG SUITE_COMMIT=66a0209221d1eaee26042cdaadda8d26ff3a6f1a
# Insights v3.52.2 (CC-P434, docs/decisions/0052-insights-trial.md) requires Frappe >=15.0.0,<18.0.0.
# AGPL-3.0, https://github.com/frappe/insights. Its code is not changed or copied into our apps.
ARG INSIGHTS_TAG=v3.52.2
ARG INSIGHTS_COMMIT=92b117a039cf0fbb075f3c39661140f4d83474dc
RUN git clone --depth 1 --branch "$HELPDESK_TAG" https://github.com/frappe/helpdesk.git apps/helpdesk \
    && test "$(git -C apps/helpdesk rev-parse HEAD)" = "$HELPDESK_COMMIT" \
    && git init -q apps/telephony \
    && git -C apps/telephony fetch -q --depth 1 https://github.com/frappe/telephony.git "$TELEPHONY_COMMIT" \
    && git -C apps/telephony checkout -q FETCH_HEAD \
    && test "$(git -C apps/telephony rev-parse HEAD)" = "$TELEPHONY_COMMIT" \
    && (cd apps/helpdesk && yarn install --frozen-lockfile) \
    && git clone --depth 1 --branch "$RAVEN_TAG" https://github.com/frappe/raven.git apps/raven \
    && test "$(git -C apps/raven rev-parse HEAD)" = "$RAVEN_COMMIT" \
    && (cd apps/raven && yarn install --frozen-lockfile) \
    && git clone --depth 1 --branch "$WIKI_TAG" https://github.com/frappe/wiki.git apps/wiki \
    && test "$(git -C apps/wiki rev-parse HEAD)" = "$WIKI_COMMIT" \
    && (cd apps/wiki && yarn install --frozen-lockfile && cd frontend && yarn install --frozen-lockfile) \
    && git init -q apps/suite \
    && git -C apps/suite fetch -q --depth 1 https://github.com/frappe/suite.git "$SUITE_COMMIT" \
    && git -C apps/suite checkout -q FETCH_HEAD \
    && test "$(git -C apps/suite rev-parse HEAD)" = "$SUITE_COMMIT" \
    && git clone --depth 1 --branch "$INSIGHTS_TAG" https://github.com/frappe/insights.git apps/insights \
    && test "$(git -C apps/insights rev-parse HEAD)" = "$INSIGHTS_COMMIT" \
    && (cd apps/insights && yarn install --frozen-lockfile)
# blurhash-python, a Raven dependency, has no Python 3.14 wheel. Its source needs a C compiler.
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg gcc libc6-dev \
    && corepack enable pnpm \
    && rm -rf /var/lib/apt/lists/*
USER frappe
# The lock lists every package missing from the tenant image, so --no-deps installs exactly the lock.
# "uv pip check" below stops the build when a dependency is missing.
COPY deploy/images/tenant-trial-requirements.lock.txt /tmp/tenant-trial-requirements.lock.txt
# The Helpdesk page reads socketio_port from common_site_config.json at build time.
RUN (cd apps/suite && pnpm install --frozen-lockfile) \
    && uv pip install --python env/bin/python --no-deps --require-hashes -r /tmp/tenant-trial-requirements.lock.txt \
    && uv pip install --python env/bin/python --no-deps -e apps/wiki -e apps/suite -e apps/telephony -e apps/helpdesk -e apps/raven -e apps/insights \
    && uv pip check --python env/bin/python \
    && env/bin/python -I apps/platform_core/platform_core/access/insights_guard_names.py apps \
    && printf '\nwiki\nsuite\ntelephony\nhelpdesk\nraven\ninsights\n' >> sites/apps.txt \
    && bench set-config -gp socketio_port 9000 \
    && bench build --apps wiki,suite,insights,telephony,helpdesk,raven

# Only the opt-in module trial uses the compatibility changes approved in decision 0055.
FROM trial AS suite-modules-trial
ARG FRAPPE17_COMMIT=bf9b89cdc325c546b08fba12b5ff0ba2cd2447f6
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends patch \
    && rm -rf /var/lib/apt/lists/*
USER frappe
RUN --mount=type=bind,source=deploy/images/add_frappe_parts.py,target=/tmp/add_frappe_parts.py \
    set -eu; \
    git init -q /tmp/frappe17; \
    git -C /tmp/frappe17 fetch -q --depth 1 https://github.com/frappe/frappe.git "$FRAPPE17_COMMIT"; \
    git -C /tmp/frappe17 checkout -q FETCH_HEAD; \
    test "$(git -C /tmp/frappe17 rev-parse HEAD)" = "$FRAPPE17_COMMIT"; \
    env/bin/python -I /tmp/add_frappe_parts.py apps/frappe /tmp/frappe17; \
    rm -rf /tmp/frappe17
# Only the local bridge comes from this repository. Suite itself is already pinned and built above.
RUN --mount=type=bind,source=apps/suite_modules,target=/tmp/suite_modules \
    set -eu; \
    cp -R /tmp/suite_modules apps/suite_modules; \
    for item in 0001-mail-list-headers.patch 0002-core-sign-in-rules.patch 0003-archived-file-space.patch; do \
        test -s "apps/suite_modules/suite-patches/$item"; \
        patch -d apps/suite -p1 --fuzz=0 < "apps/suite_modules/suite-patches/$item"; \
    done; \
    uv pip install --python env/bin/python --no-deps -e apps/suite_modules; \
    uv pip check --python env/bin/python; \
    test "$(grep -cx suite sites/apps.txt)" = 1; \
    test "$(grep -cx suite_modules sites/apps.txt)" = 0; \
    sed -i 's/^suite$/suite_modules\nsuite/' sites/apps.txt; \
    ln -sfn "$PWD/apps/suite_modules/suite_modules/public" assets/suite_modules

# No target selected: keep the standard trial, without the bridge or its Frappe changes.
FROM trial AS default-trial
