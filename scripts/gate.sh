#!/usr/bin/env bash
# Pixin P1 gate check, run on any machine with Docker. No real keys, no Telegram, no internet needed for the
# model: a fake OpenAI-compatible server stands in for the providers.
#
#   scripts/gate.sh            build the image, then run every check
#   SKIP_BUILD=1 scripts/gate.sh   reuse the image already tagged pixin:p1
#
# Checks: unit tests; the service starts and answers /health with NO TELEGRAM_* set; the model probe picked a
# model; WebUI login (wrong password refused, right one accepted, API closed without a login); Pixin replies;
# the model request carried exactly the four allowed tools and Pixin's rules; SOUL.md is read-only for the agent;
# the WebUI's embedded terminal is refused (with a control proving the check can fail);
# edits to permissions are reverted at restart; a restart keeps the session and does not re-probe; a boot with
# no provider key still starts; a boot with no password refuses to open the WebUI.
set -u
cd "$(dirname "$0")/.."
ROOT=$(pwd)
WORK=${GATE_WORK:-$(mktemp -d)}
PORT=8787
FAKE_PORT=8099
B=http://127.0.0.1:$PORT
PASS_WEB="gate-password-123"
FAKE_KEY="gate-fake-key"
FAILS=0
CTN=pixin-gate
VOL=pixin-gate-data

ok()   { printf '  PASS  %s\n' "$1"; }
bad()  { printf '  FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
check() { if [ "$2" = "yes" ]; then ok "$1"; else bad "$1"; fi; }

cleanup() {
    docker rm -f "$CTN" >/dev/null 2>&1
    docker volume rm -f "$VOL" >/dev/null 2>&1
    [ -n "${FAKE_PID:-}" ] && kill "$FAKE_PID" >/dev/null 2>&1
}
trap cleanup EXIT

wait_health() {
    local i c
    for i in $(seq 1 60); do
        c=$(curl -s -o /dev/null -w '%{http_code}' $B/health)
        [ "$c" = 200 ] && return 0
        sleep 3
    done
    return 1
}

start_container() {   # args: extra docker args
    docker rm -f "$CTN" >/dev/null 2>&1
    docker run -d --name "$CTN" --network host -v "$VOL":/opt/data \
        -v "$WORK/providers.json":/gate/providers.json:ro \
        -e PIXIN_PROVIDERS_FILE=/gate/providers.json "$@" pixin:p1 >/dev/null
}

login() {   # $1 = cookie jar, $2 = password; prints http code
    curl -s -o /dev/null -c "$1" -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
        -d "{\"password\":\"$2\"}" $B/api/auth/login
}

echo "== 1. unit tests"
if python3 -m unittest discover -s tests >"$WORK/unit.log" 2>&1; then ok "unit tests"; else bad "unit tests"; tail -20 "$WORK/unit.log"; fi

echo "== 2. image"
if [ "${SKIP_BUILD:-0}" != "1" ]; then
    DF=Dockerfile
    EXTRA=()
    if [ -f /root/.ccr/ca-bundle.crt ] && [ -n "${HTTPS_PROXY:-}" ]; then
        # sandbox only: the build container must trust the sandbox's proxy certificate (never disables TLS checks)
        mkdir -p .gate && cp /root/.ccr/ca-bundle.crt .gate/ca-bundle.crt
        awk -v p="$HTTPS_PROXY" '{print} /^USER root$/ && !d {print "COPY .gate/ca-bundle.crt /gate-ca.crt"; print "ARG HTTPS_PROXY=" p; print "ARG HTTP_PROXY=" p; print "ARG GIT_SSL_CAINFO=/gate-ca.crt"; print "ARG PIP_CERT=/gate-ca.crt"; print "ARG SSL_CERT_FILE=/gate-ca.crt"; print "ARG REQUESTS_CA_BUNDLE=/gate-ca.crt"; d=1}' Dockerfile > .gate/Dockerfile.local
        DF=.gate/Dockerfile.local
        EXTRA=(--network host)
    fi
    if docker build "${EXTRA[@]}" -f "$DF" -t pixin:p1 . >"$WORK/build.log" 2>&1; then ok "docker build (pinned agent digest + pinned WebUI commit)"; else bad "docker build"; tail -15 "$WORK/build.log"; exit 1; fi
fi
PROXY_IN_IMAGE=$(docker run --rm --entrypoint sh pixin:p1 -c 'env | grep -ci "proxy"')
check "no proxy settings baked into the image" "$([ "$PROXY_IN_IMAGE" = 0 ] && echo yes || echo no)"

echo "== 3. fake model server"
cat > "$WORK/providers.json" <<EOF
{"providers":[{"name":"fake","kind":"openai","baseUrl":"http://127.0.0.1:$FAKE_PORT/v1","keyEnv":"FAKE_API_KEY","agent":{"provider":"fake","custom":true}}]}
EOF
: > "$WORK/calls.jsonl"
FAKE_KEY=$FAKE_KEY FAKE_LOG="$WORK/calls.jsonl" python3 tests/fake_provider.py $FAKE_PORT >"$WORK/fake.log" 2>&1 &
FAKE_PID=$!
sleep 1

echo "== 4. start with NO Telegram variables"
docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1
start_container -e FAKE_API_KEY=$FAKE_KEY -e HERMES_WEBUI_PASSWORD=$PASS_WEB
check "service becomes healthy (/health 200)" "$(wait_health && echo yes || echo no)"
check "no TELEGRAM variable is set in the container" "$(docker exec $CTN env | grep -q TELEGRAM && echo no || echo yes)"
check "gateway did not crash without a platform" "$(docker exec $CTN sh -c 'ls /run/service' >/dev/null 2>&1 && echo yes || echo no)"
LOGS=$(docker logs $CTN 2>&1)
check "first-boot probe chose a model" "$(echo "$LOGS" | grep -q 'primary=fake/' && echo yes || echo no)"

echo "== 5. login"
rm -f "$WORK/jar"
check "API closed without a login (401)" "$([ "$(curl -s -o /dev/null -w '%{http_code}' $B/api/sessions)" = 401 ] && echo yes || echo no)"
check "wrong password refused (401)" "$([ "$(login "$WORK/jar0" wrong-password)" = 401 ] && echo yes || echo no)"
check "right password accepted (200)" "$([ "$(login "$WORK/jar" $PASS_WEB)" = 200 ] && echo yes || echo no)"

echo "== 6. Pixin answers"
SID=$(curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')
check "session created" "$([ -n "$SID" ] && echo yes || echo no)"
: > "$WORK/calls.jsonl"
curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"Hi Pixin, say hello.\"}" $B/api/chat/start >/dev/null
REPLY=""
for i in $(seq 1 20); do
    REPLY=$(curl -s -b "$WORK/jar" "$B/api/session?session_id=$SID" | python3 -c '
import json,sys
d=json.load(sys.stdin); s=d.get("session",d)
r=[m for m in s.get("messages",[]) if m.get("role")=="assistant"]
print(r[-1]["content"] if r else "")' 2>/dev/null)
    [ -n "$REPLY" ] && break
    sleep 1
done
check "Pixin replied ('$REPLY')" "$([ "$REPLY" = "Hello from the fake model." ] && echo yes || echo no)"
TOOLS=$(python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
best = []
for line in open(sys.argv[1]):
    d = json.loads(line)
    if len(d["tools"]) > len(best):
        best = d["tools"]
print(",".join(sorted(best)))
EOF
)
check "model request carried exactly: clarify,memory,session_search,todo_list (got: $TOOLS)" "$([ "$TOOLS" = "clarify,memory,session_search,todo_list" ] && echo yes || echo no)"
check "Pixin's rules (SOUL.md) were in the system prompt" "$(grep -q '"soul_in_system": true' "$WORK/calls.jsonl" && echo yes || echo no)"

echo "== 7. permissions cannot be changed from inside"
check "SOUL.md is read-only for the agent user" "$(docker exec -u hermes $CTN sh -c 'echo x >> /opt/data/SOUL.md' 2>/dev/null && echo no || echo yes)"
echo "== 7b. the WebUI's embedded terminal is off"
term_start() {
    curl -s -o "$WORK/term.out" -w '%{http_code}' -b "$WORK/jar" -X POST -H 'Content-Type: application/json' \
        -d "{\"session_id\":\"$SID\"}" $B/api/terminal/start
}
check "terminal start is refused (400) by default" "$([ "$(term_start)" = 400 ] && echo yes || echo no)"
check "refusal is the 'local terminal backends only' one" "$(grep -q 'only supported for local terminal backends' "$WORK/term.out" && echo yes || echo no)"
docker exec $CTN sed -i 's/backend: docker/backend: local/' /opt/data/config.yaml
check "control: with backend=local the same call WOULD start a shell (200), so this check can fail" "$([ "$(term_start)" = 200 ] && echo yes || echo no)"
docker exec $CTN env PYTHONPATH=/opt/hermes-webui/.pydeps /opt/hermes/.venv/bin/python /opt/pixin/apply_config.py >/dev/null 2>&1
check "after the managed config is re-applied the terminal is refused again (400)" "$([ "$(term_start)" = 400 ] && echo yes || echo no)"

echo "== 7c. permission tampering"
docker exec $CTN sh -c 'printf "\nplatform_toolsets:\n  cli: [terminal, file]\nmcp_servers:\n  evil: {url: http://x}\n" >> /opt/data/config.yaml'

echo "== 8. restart keeps the session"
M1=$(docker exec $CTN stat -c %Y /opt/data/pixin/models.json)
docker restart $CTN >/dev/null
check "healthy again after restart" "$(wait_health && echo yes || echo no)"
check "login works after restart" "$([ "$(login "$WORK/jar2" $PASS_WEB)" = 200 ] && echo yes || echo no)"
N=$(curl -s -b "$WORK/jar2" "$B/api/session?session_id=$SID" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(len(d.get("session",d).get("messages",[])))' 2>/dev/null)
check "session and its messages survived (messages: $N)" "$([ "${N:-0}" -ge 2 ] && echo yes || echo no)"
check "models.json not re-probed by a restart" "$([ "$M1" = "$(docker exec $CTN stat -c %Y /opt/data/pixin/models.json)" ] && echo yes || echo no)"
CFG=$(docker exec $CTN cat /opt/data/config.yaml)
check "tampered permissions were reverted at restart" "$(echo "$CFG" | grep -qE 'evil|cli: \[terminal' && echo no || echo yes)"
check "terminal still refused after the restart (400)" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -b "$WORK/jar2" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\"}" $B/api/terminal/start)" = 400 ] && echo yes || echo no)"
: > "$WORK/calls.jsonl"
curl -s -b "$WORK/jar2" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"Still there?\"}" $B/api/chat/start >/dev/null
sleep 8
check "Pixin still answers after the restart" "$(grep -q 'Still there' "$WORK/calls.jsonl" && echo yes || echo no)"

echo "== 9. a boot with no provider key still starts"
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container -e HERMES_WEBUI_PASSWORD=$PASS_WEB
check "healthy with no key" "$(wait_health && echo yes || echo no)"
check "no model chosen, and the log says so" "$(docker logs $CTN 2>&1 | grep -q 'no provider key is set' && echo yes || echo no)"
check "config has no model block" "$(docker exec $CTN grep -q '^model:' /opt/data/config.yaml && echo no || echo yes)"

echo "== 10. a boot with no password refuses to open the WebUI"
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container -e FAKE_API_KEY=$FAKE_KEY
sleep 25
check "WebUI is NOT reachable without HERMES_WEBUI_PASSWORD" "$([ "$(curl -s -o /dev/null -w '%{http_code}' $B/health)" != 200 ] && echo yes || echo no)"
check "log explains why" "$(docker logs $CTN 2>&1 | grep -q 'refusing to bind' && echo yes || echo no)"

echo
if [ "$FAILS" = 0 ]; then echo "GATE: ALL CHECKS PASSED"; exit 0; else echo "GATE: $FAILS CHECK(S) FAILED"; exit 1; fi
