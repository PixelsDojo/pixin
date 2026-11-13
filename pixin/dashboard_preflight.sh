# shellcheck shell=sh
# Sourced by both dashboard services. The Hermes dashboard is an admin console, so it only starts when it is
# switched on AND set up safely. Returns 0 = go, 10 = switched off (quiet), 11 = refused (PIXIN_DASH_REASON says why).
pixin_dashboard_preflight() {
    case "${HERMES_DASHBOARD:-0}" in
        1|true|TRUE|True|yes|YES|Yes) ;;
        *) return 10 ;;
    esac
    if [ -z "${HERMES_DASHBOARD_BASIC_AUTH_USERNAME:-}" ]; then
        PIXIN_DASH_REASON="HERMES_DASHBOARD_BASIC_AUTH_USERNAME is not set. The dashboard is never started without a login."
        return 11
    fi
    pw="${HERMES_DASHBOARD_BASIC_AUTH_PASSWORD:-}"
    if [ "${#pw}" -lt 20 ]; then
        PIXIN_DASH_REASON="HERMES_DASHBOARD_BASIC_AUTH_PASSWORD must be at least 20 characters (it is ${#pw})."
        return 11
    fi
    if [ "$pw" = "${HERMES_WEBUI_PASSWORD:-}" ]; then
        PIXIN_DASH_REASON="HERMES_DASHBOARD_BASIC_AUTH_PASSWORD must differ from HERMES_WEBUI_PASSWORD."
        return 11
    fi
    url="${HERMES_DASHBOARD_PUBLIC_URL:-}"
    case "$url" in
        https://*) ;;
        http://*)
            if [ "${PIXIN_DASHBOARD_ALLOW_HTTP:-0}" != "1" ]; then
                PIXIN_DASH_REASON="HERMES_DASHBOARD_PUBLIC_URL must start with https:// (got http://)."
                return 11
            fi ;;
        *)
            PIXIN_DASH_REASON="HERMES_DASHBOARD_PUBLIC_URL is not set. Set it to the dashboard's own https:// domain."
            return 11 ;;
    esac
    host="${url#*://}"; host="${host%%/*}"; host="${host%%:*}"
    case "$host" in
        ""|localhost|127.*|0.0.0.0|::1|\[::1\])
            PIXIN_DASH_REASON="HERMES_DASHBOARD_PUBLIC_URL must name the real public domain, not a local address."
            return 11 ;;
    esac
    return 0
}
