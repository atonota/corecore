# Build context is the backend folder:
#   docker build -f deploy/images/tenant.Dockerfile .
# The image holds code and built assets only. Site data, site_config.json and secrets live in
# volumes and server files (docs/dagitim/ortamlar.md). The development image is dev/Dockerfile.tenant;
FROM frappe/erpnext:v16.64.1@sha256:c5b0fa5039cda463406452d1298b723079fb915ab88806e16db66dcfe5c33e8d
# Text recognition for scanned PDF pages (G-156): Tesseract with Turkish and English data.
# The image keeps the bench user; only this step runs as root.
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-tur tesseract-ocr-eng nftables \
    && rm -rf /var/lib/apt/lists/*
# Fonts for PDF text in Latin, Arabic, Hebrew and CJK scripts (CC-P277). License: OFL-1.1.
# fonts-noto-core holds Noto Sans, Noto Sans Arabic and Noto Sans Hebrew. fonts-noto-cjk holds
# Noto Sans CJK. Chrome finds them through fontconfig. tenant-fonts.conf puts them before the
# DejaVu fonts of the base image. The build stops if a family is missing or not chosen.
COPY --chmod=0644 deploy/images/tenant-fonts.conf /etc/fonts/local.conf
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-core fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && fc-cache -f \
    && for family in NotoSans-Regular NotoSansArabic-Regular NotoSansHebrew-Regular NotoSansCJK-Regular; do \
        fc-list : file | grep -q "/$family\." || { echo "missing font $family" >&2; exit 1; }; \
    done \
    && for script in en:NotoSans-Regular ar:NotoSansArabic-Regular he:NotoSansHebrew-Regular ja:NotoSansCJK-Regular; do \
        fc-match -f "%{file}" "sans-serif:lang=${script%%:*}" | grep -q "/${script#*:}\." \
            || { echo "sans-serif for ${script%%:*} is not ${script#*:}" >&2; exit 1; }; \
    done
COPY --chmod=0644 deploy/images/tenant-egress.py /usr/local/lib/tenant-egress.py
COPY --chmod=0644 deploy/images/tenant-egress-proxy.py /usr/local/lib/tenant-egress-proxy.py
USER frappe
COPY --chown=1000:0 libs/oidc_verify /tmp/oidc_verify
# atonota_login decision code (G-161). Frappe imports the package; the code is not copied into the app.
COPY --chown=1000:0 identity/atonota_login /tmp/atonota_login
COPY --chown=1000:0 apps/platform_core /home/frappe/frappe-bench/apps/platform_core
COPY --chown=1000:0 apps/tr_localization /home/frappe/frappe-bench/apps/tr_localization
COPY --chown=1000:0 contracts/platform_core-ai.openapi.yaml contracts/platform_core-identity.openapi.yaml contracts/platform_core-access.openapi.yaml /home/frappe/frappe-bench/contracts/
COPY --chown=1000:0 contracts/platform_core-model-gateway.openapi.yaml /home/frappe/frappe-bench/apps/platform_core/contracts/
# Helpdesk v16.4.0 and Telephony (CC-P385, docs/decisions/0048-helpdesk-telephony-trial.md): separate apps
# from their own repositories at pinned commits. AGPL-3.0; their code is not changed or copied into our apps.
# Helpdesk requires Frappe >=16.68,<17 and Telephony. The image carries the code; only the trial site installs it.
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
COPY deploy/images/tenant-requirements.lock.txt /tmp/tenant-requirements.lock.txt
RUN uv pip install --python env/bin/python --require-hashes -r /tmp/tenant-requirements.lock.txt \
    && uv pip install --python env/bin/python --no-deps -e apps/tr_localization \
    && uv pip install --python env/bin/python --no-deps -e apps/platform_core \
    && uv pip install --python env/bin/python --no-deps -e apps/telephony -e apps/helpdesk \
    && uv pip install --python env/bin/python --no-deps /tmp/oidc_verify \
    && uv pip install --python env/bin/python --no-deps /tmp/atonota_login \
    && uv pip check --python env/bin/python \
    && rm -rf /tmp/oidc_verify /tmp/atonota_login \
    && printf '\ntr_localization\nplatform_core\ntelephony\nhelpdesk\n' >> sites/apps.txt \
    && bench build --apps platform_core,tr_localization,telephony,helpdesk
