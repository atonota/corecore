# The trial environment only: the tenant image plus Helpdesk and Telephony (CC-P385,
# docs/decisions/0048-helpdesk-telephony-trial.md). deploy/parity/parity.py builds it on top of the
# tenant image. deploy/bin/build-release never builds it, so no release image carries these apps.
#   docker build -f deploy/images/tenant-trial.Dockerfile --build-arg TENANT_IMAGE=<tenant image> .
ARG TENANT_IMAGE
FROM ${TENANT_IMAGE}
# Separate apps from their own repositories at pinned commits. AGPL-3.0; their code is not changed
# or copied into our apps. Helpdesk requires Frappe >=16.68,<17 and Telephony.
ARG HELPDESK_TAG=v16.4.0
ARG HELPDESK_COMMIT=251c77ee432d943c5bba371a517c7b3c858e8346
ARG TELEPHONY_COMMIT=ce3eed5283b4145c4d9fd9e79f3fc24aff0a5896
RUN git clone --depth 1 --branch "$HELPDESK_TAG" https://github.com/frappe/helpdesk.git apps/helpdesk \
    && test "$(git -C apps/helpdesk rev-parse HEAD)" = "$HELPDESK_COMMIT" \
    && git init -q apps/telephony \
    && git -C apps/telephony fetch -q --depth 1 https://github.com/frappe/telephony.git "$TELEPHONY_COMMIT" \
    && git -C apps/telephony checkout -q FETCH_HEAD \
    && test "$(git -C apps/telephony rev-parse HEAD)" = "$TELEPHONY_COMMIT" \
    && (cd apps/helpdesk && yarn install --frozen-lockfile)
# The lock lists every package missing from the tenant image, so --no-deps installs exactly the lock.
# "uv pip check" below stops the build when a dependency is missing.
COPY deploy/images/tenant-trial-requirements.lock.txt /tmp/tenant-trial-requirements.lock.txt
# The Helpdesk page reads socketio_port from common_site_config.json at build time.
RUN uv pip install --python env/bin/python --no-deps --require-hashes -r /tmp/tenant-trial-requirements.lock.txt \
    && uv pip install --python env/bin/python --no-deps -e apps/telephony -e apps/helpdesk \
    && uv pip check --python env/bin/python \
    && printf '\ntelephony\nhelpdesk\n' >> sites/apps.txt \
    && bench set-config -gp socketio_port 9000 \
    && bench build --apps telephony,helpdesk
