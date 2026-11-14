#!/bin/sh
# Runs at the very start of s6 stage 2 (S6_STAGE2_HOOK), BEFORE s6-rc-compile reads /etc/s6-overlay/s6-rc.d and
# before Hermes' own boot step. It removes, AT BOOT, what Pixin must never run, whatever the image layers contain
# (a platform that mishandles deleted files in image layers would otherwise bring them back):
#   - the agent's own "dashboard" service: an admin console with no filter that can read and change API keys and .env,
#     read and write files and open a terminal. Pixin's only web UI is the WebUI. Setting HERMES_DASHBOARD changes nothing.
#   - the agent's ~58 bundled skills (the boot step only copies them into the volume when this folder exists).
# Always exits 0. PIXIN_TEST_ROOT lets the tests run it on a scratch tree.
R="${PIXIN_TEST_ROOT:-}"
removed=""
if [ -e "$R/etc/s6-overlay/s6-rc.d/dashboard" ]; then
    rm -rf "$R/etc/s6-overlay/s6-rc.d/dashboard"; removed="$removed agent-dashboard-service"
fi
if [ -e "$R/etc/s6-overlay/s6-rc.d/user/contents.d/dashboard" ]; then
    rm -f "$R/etc/s6-overlay/s6-rc.d/user/contents.d/dashboard"; removed="$removed dashboard-in-active-bundle"
fi
if [ -e "$R/opt/hermes/skills" ]; then
    rm -rf "$R/opt/hermes/skills"; removed="$removed bundled-skills-folder"
fi
# the dashboard switch must read as off for everything the agent starts, even if the platform sets it
if [ -e "$R/run/s6/container_environment/HERMES_DASHBOARD" ]; then
    rm -f "$R/run/s6/container_environment/HERMES_DASHBOARD"; removed="$removed HERMES_DASHBOARD-variable"
fi
if [ -n "$removed" ]; then
    echo "[pixin] stage2-prune: removed at boot:$removed (they were still in this container's image or environment)"
else
    echo "[pixin] stage2-prune: nothing to remove (the agent's own dashboard service and the bundled skills are not in this image)"
fi
exit 0
