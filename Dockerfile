# Pixin: Hermes Agent + Hermes WebUI in ONE container, ONE volume at /opt/data, ONE HERMES_HOME.
#
# Everything is pinned:
#   - Hermes Agent: release v0.22.5, by image digest (the digest is the manifest list, so it also works on
#     Railway's amd64 builders and on arm64 laptops). To upgrade: change tag AND digest together, run the tests.
#   - Hermes WebUI: upstream commit 01af020 (nesquena/hermes-webui, 20 Oct 2026), fetched by commit hash and
#     checked after checkout. Nothing is taken from the Lizzyland fork.
ARG HERMES_AGENT_IMAGE=nousresearch/hermes-agent:v0.22.5@sha256:9c5561579f3ffdf333401797094ac3a743738d6c25d40f4331c7bf77b694238d
FROM ${HERMES_AGENT_IMAGE}

USER root

# ---- WebUI source, fetched by commit hash (root-owned, read-only for the runtime user) ----
ARG WEBUI_REPO=https://github.com/nesquena/hermes-webui
ARG WEBUI_COMMIT=01af02003fba4e495b3015d3804de71aa7f9dbdb
RUN set -eu; \
    mkdir /opt/hermes-webui; cd /opt/hermes-webui; \
    git init -q; \
    git fetch --depth 1 "$WEBUI_REPO" "$WEBUI_COMMIT"; \
    git checkout -q FETCH_HEAD; \
    [ "$(git rev-parse HEAD)" = "$WEBUI_COMMIT" ]; \
    rm -rf .git .github tests docs; \
    echo "__version__ = 'pixin-${WEBUI_COMMIT}'" > api/_version.py; \
    chown -R root:root /opt/hermes-webui; \
    chmod -R a+rX,go-w /opt/hermes-webui

# ---- WebUI Python deps ----
# The agent venv is sealed. Install only what it lacks into a side dir, built with the same base
# interpreter the venv was made from (ABI match). PyYAML also serves pixin/apply_config.py.
RUN set -eu; \
    AGENT_PY=/opt/hermes/.venv/bin/python; \
    BASE_PY=/usr/local/bin/python3; \
    [ "$($AGENT_PY -c 'import sys;print(sys.version_info[:2])')" = "$($BASE_PY -c 'import sys;print(sys.version_info[:2])')" ]; \
    mkdir -p /opt/hermes-webui/.pydeps; \
    need=""; \
    "$AGENT_PY" -c 'import yaml' 2>/dev/null || need="$need pyyaml>=6.0"; \
    "$AGENT_PY" -c 'import cryptography' 2>/dev/null || need="$need cryptography>=42.0"; \
    if [ -n "$need" ]; then \
        "$BASE_PY" -m venv /tmp/webui-pip; \
        /tmp/webui-pip/bin/pip install --no-cache-dir --target /opt/hermes-webui/.pydeps $need; \
        rm -rf /tmp/webui-pip; \
    fi; \
    chmod -R a+rX,go-w /opt/hermes-webui/.pydeps; \
    PYTHONPATH=/opt/hermes-webui/.pydeps "$AGENT_PY" -c 'import yaml, cryptography; print("webui deps OK")'

# ---- Pixin: rules, model probe, config applier (root-owned, read-only) ----
COPY pixin/ /opt/pixin/
ARG RAILWAY_GIT_COMMIT_SHA=unknown
ARG RAILWAY_GIT_BRANCH=unknown
RUN echo "railway branch=${RAILWAY_GIT_BRANCH} commit=${RAILWAY_GIT_COMMIT_SHA} features=no-bundled-skills,no-agent-dashboard,boot-prune,probe-v4,wiki-tools-v1,run-once,night-engine" > /opt/pixin/BUILD_INFO \
 && chown -R root:root /opt/pixin && chmod -R a+rX,go-w /opt/pixin

# boot steps: 005 writes the stamped config + read-only SOUL.md BEFORE Hermes' own setup (no schema migration);
# 20 probes the models on first boot and re-applies Pixin's managed settings
COPY etc/cont-init.d/005-pixin-seed /etc/cont-init.d/005-pixin-seed
COPY etc/cont-init.d/20-pixin-setup /etc/cont-init.d/20-pixin-setup
RUN chmod 0755 /etc/cont-init.d/005-pixin-seed /etc/cont-init.d/20-pixin-setup

# ---- No bundled skills, no dashboard (the agent's own admin dashboard can never start) ----
# The agent's own dashboard service and its ~58 bundled skills are removed in two ways:
#   1. here, in the image (clean when the platform applies image-layer deletions);
#   2. AT BOOT by pixin/stage2-prune.sh, which s6 runs (S6_STAGE2_HOOK) before it reads the service list and before
#      Hermes' own boot step. This one does not depend on how the platform unpacks image layers.
RUN rm -rf /opt/hermes/skills /etc/s6-overlay/s6-rc.d/dashboard \
 && rm -f /etc/s6-overlay/s6-rc.d/user/contents.d/dashboard

# ---- s6 services: hermes-webui (the chat), pixin-probe (re-tests models), pixin-runonce (the PIXIN_RUN_ONCE job), pixin-night (the night engine + the approval bot) ----
COPY railway/s6/hermes-webui/ /etc/s6-overlay/s6-rc.d/hermes-webui/
COPY railway/s6/pixin-probe/ /etc/s6-overlay/s6-rc.d/pixin-probe/
COPY railway/s6/pixin-runonce/ /etc/s6-overlay/s6-rc.d/pixin-runonce/
COPY railway/s6/pixin-night/ /etc/s6-overlay/s6-rc.d/pixin-night/
RUN set -eu; \
    for name in hermes-webui pixin-probe pixin-runonce pixin-night; do \
        svc=/etc/s6-overlay/s6-rc.d/$name; \
        chmod 0755 "$svc/run" "$svc/finish"; chmod 0644 "$svc/type"; \
        mkdir -p "$svc/dependencies.d"; \
        touch "$svc/dependencies.d/base" "$svc/dependencies.d/legacy-cont-init"; \
        touch /etc/s6-overlay/s6-rc.d/user/contents.d/$name; \
    done

# Defaults. HERMES_HOME=/opt/data is inherited from the base image: the one volume, the one home.
ENV HERMES_WEBUI_HOST=0.0.0.0 \
    HERMES_WEBUI_PORT=8787 \
    HERMES_WEBUI_STATE_DIR=/opt/data/webui \
    HERMES_WEBUI_SKIP_ONBOARDING=1 \
    HERMES_WEBUI_BOT_NAME=Pixin \
    HERMES_DASHBOARD=0 \
    S6_STAGE2_HOOK="sh /opt/pixin/stage2-prune.sh" \
    PIXIN_DATA_DIR=/opt/data/pixin

EXPOSE 8787

# The gateway (Telegram, cron) stays the container's main program; it runs fine with no TELEGRAM_* set.
# No VOLUME line: Railway rejects it. The Railway volume mounted at /opt/data does the job.
ENTRYPOINT ["/opt/hermes/docker/entrypoint-dispatch.sh"]
CMD ["gateway", "run"]
