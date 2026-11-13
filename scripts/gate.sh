#!/usr/bin/env bash
# Pixin gate check. Needs Docker. No real keys, no Telegram, no internet for the models: four fake
# OpenAI-compatible servers stand in for the providers, each with a failure mode the probe must survive:
#   openrouter  fast, offers ":free" models AND a paid one (the paid one must never be asked for anything)
#   fakea       its newest model always answers 429 (a free tier with no quota for it)
#   fakeb       answers 9 seconds late (slower than the website's old latency caps)
#   fakec       normal, but its key is only 5 characters (unusual: must be noted, not refused) and it refuses Python's
#               default User-Agent with 403 "error code: 1010" like Cloudflare in front of Groq (the probe must not send it)
#   fakeq       out of DAILY quota (every model answers 429 "exceeded your current quota"): asked ONCE, then left alone
#
#   scripts/gate.sh                   build the image, then run every check
#   SKIP_BUILD=1 scripts/gate.sh      reuse the image already tagged pixin:p1
#
# Covers: unit tests; the pinned agent's own behaviour inside the image (schema stamp, exact toolsets, the paid
# OpenRouter lane refused - with a control proving the check can fail, provider variable names and URLs);
# start with no Telegram; a model chain of at least 2 fallbacks across different providers; no config migration;
# no bundled skills; no dashboard; WebUI terminal off; login; Pixin replies with exactly the four tools; every
# request to the OpenRouter stand-in is for a :free model; permission tampering reverted (within a minute and at
# restart); a restart keeps the session; an old Railway-style volume is cleaned up and re-probed; boots with no key
# or no password.
set -u
cd "$(dirname "$0")/.."
ROOT=$(pwd)
WORK=${GATE_WORK:-$(mktemp -d)}
PORT=8787
B=http://127.0.0.1:$PORT
PASS_WEB="gate-password-123"
FAILS=0
CTN=pixin-gate
VOL=pixin-gate-data
FAKE_PIDS=""

ok()    { printf '  PASS  %s\n' "$1"; }
bad()   { printf '  FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
check() { if [ "$2" = "yes" ]; then ok "$1"; else bad "$1"; fi; }
yn()    { if [ "$1" = "$2" ]; then echo yes; else echo no; fi; }

cleanup() {
    docker rm -f "$CTN" >/dev/null 2>&1
    docker volume rm -f "$VOL" >/dev/null 2>&1
    for p in $FAKE_PIDS; do kill "$p" >/dev/null 2>&1; done
}
trap cleanup EXIT

if ! docker info >/dev/null 2>&1; then echo "Docker is not running: this is NOT a pass."; exit 2; fi

wait_health() {
    local i c
    for i in $(seq 1 60); do
        c=$(curl -s -o /dev/null -w '%{http_code}' $B/health)
        [ "$c" = 200 ] && return 0
        sleep 3
    done
    return 1
}

start_fake() {   # name port env...
    local name=$1 port=$2; shift 2
    env FAKE_NAME="$name" FAKE_LOG="$WORK/calls.jsonl" "$@" python3 tests/fake_provider.py "$port" >"$WORK/fake-$name.log" 2>&1 &
    FAKE_PIDS="$FAKE_PIDS $!"
}

start_container() {   # extra docker args
    docker rm -f "$CTN" >/dev/null 2>&1
    docker run -d --name "$CTN" --network host -v "$VOL":/opt/data \
        -v "$WORK/providers.json":/gate/providers.json:ro \
        -e PIXIN_PROVIDERS_FILE=/gate/providers.json "$@" pixin:p1 >/dev/null
}

ALL_KEYS=(-e OPENROUTER_API_KEY=gate-or-key-0123456789abcdef -e OPENROUTER_BASE_URL=http://127.0.0.1:8100/v1
          -e FAKEA_KEY=gate-a-key-0123456789abcdef -e FAKEB_KEY=gate-b-key-0123456789abcdef -e FAKEC_KEY=c-key
          -e FAKEQ_KEY=gate-q-key-0123456789abcdef
          -e PIXIN_PROBE_TIMEOUT_MS=25000)

login() {   # cookie jar, password -> http code
    curl -s -o /dev/null -c "$1" -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
        -d "{\"password\":\"$2\"}" $B/api/auth/login
}

cfg_py() {   # prints "<primary> <fallback count> <distinct providers other than primary> <schema> <toolsets-ok> <tampered>"
    docker exec $CTN cat /opt/data/config.yaml 2>/dev/null | python3 -c '
import sys, yaml
c = yaml.safe_load(sys.stdin) or {}
prim = (c.get("model") or {}).get("provider", "none")
fb = [f.get("provider") for f in c.get("fallback_providers") or []]
want = ["memory", "todo", "session_search", "clarify"]
ts_ok = all(v == want for v in (c.get("platform_toolsets") or {}).values()) and c.get("toolsets") == want and bool(c.get("platform_toolsets"))
tampered = "evil" in (c.get("mcp_servers") or {})
print(prim, len(fb), len(set(fb) - {prim}), c.get("_config_version", "none"), "yes" if ts_ok else "no", "yes" if tampered else "no")'
}

echo "== 1. unit tests"
if python3 -W error::ResourceWarning -m unittest discover -s tests >"$WORK/unit.log" 2>&1; then ok "unit tests ($(grep -E '^Ran' "$WORK/unit.log"))"; else bad "unit tests"; tail -25 "$WORK/unit.log"; fi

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
check "no proxy settings baked into the image" "$(yn "$(docker run --rm --entrypoint sh pixin:p1 -c 'env | grep -ci proxy')" 0)"
check "bundled skills are not in the image" "$(yn "$(docker run --rm --entrypoint sh pixin:p1 -c 'ls /opt/hermes/skills 2>/dev/null | wc -l')" 0)"

echo "== 3. the pinned agent itself, inside the image"
IMG_RUN() { docker run --rm --entrypoint sh -v "$ROOT/tests:/t:ro" -e HERMES_HOME=/tmp/h -e PIXIN_DATA_DIR=/tmp/h/pixin \
    -e PYTHONPATH=/opt/hermes-webui/.pydeps pixin:p1 -c "$1"; }
OUT=$(IMG_RUN 'mkdir -p /tmp/h/pixin && echo "{\"selection\":{\"primary\":{\"provider\":\"groq\",\"model\":\"m\"},\"fallbacks\":[{\"provider\":\"gemini\",\"model\":\"m\"},{\"provider\":\"nvidia\",\"model\":\"m\"},{\"provider\":\"openrouter\",\"model\":\"m:free\"}]}}" > /tmp/h/pixin/models.json && /opt/hermes/.venv/bin/python /opt/pixin/apply_config.py >/dev/null && cd /opt/hermes && /opt/hermes/.venv/bin/python /t/in_image_checks.py managed' 2>&1); RC=$?
echo "$OUT" | grep -E "^\s+(PASS|FAIL)" ; [ $RC = 0 ] && ok "in-image agent checks" || { bad "in-image agent checks"; echo "$OUT" | tail -12; }
OUT=$(IMG_RUN 'mkdir -p /tmp/h && printf "_config_version: 51\nauxiliary:\n  free_only: false\n" > /tmp/h/config.yaml && cd /opt/hermes && /opt/hermes/.venv/bin/python /t/in_image_checks.py control' 2>&1); RC=$?
echo "$OUT" | grep -E "^\s+(PASS|FAIL)"; [ $RC = 0 ] && ok "in-image control check" || { bad "in-image control check"; echo "$OUT" | tail -8; }

echo "== 4. four fake model servers"
cat > "$WORK/providers.json" <<EOF
{"providers":[
 {"name":"openrouter","kind":"openai","baseUrl":"http://127.0.0.1:8100/v1","keyEnv":"OPENROUTER_API_KEY","freeOnly":true,"agent":{"provider":"openrouter"}},
 {"name":"fakea","kind":"openai","baseUrl":"http://127.0.0.1:8101/v1","keyEnv":"FAKEA_KEY","agent":{"provider":"fakea","custom":true}},
 {"name":"fakeb","kind":"openai","baseUrl":"http://127.0.0.1:8102/v1","keyEnv":"FAKEB_KEY","agent":{"provider":"fakeb","custom":true}},
 {"name":"fakec","kind":"openai","baseUrl":"http://127.0.0.1:8103/v1","keyEnv":"FAKEC_KEY","agent":{"provider":"fakec","custom":true}},
 {"name":"fakeq","kind":"openai","baseUrl":"http://127.0.0.1:8104/v1","keyEnv":"FAKEQ_KEY","agent":{"provider":"fakeq","custom":true}}]}
EOF
: > "$WORK/calls.jsonl"
start_fake openrouter 8100 FAKE_KEY=gate-or-key-0123456789abcdef FAKE_OPENROUTER=1 FAKE_MODELS="or/model-a:free,or/model-b:free,or/paid-large"
start_fake fakea 8101 FAKE_KEY=gate-a-key-0123456789abcdef FAKE_MODELS="a-2.0-70b,a-1.0-8b" FAKE_429_MODELS=a-2.0-70b FAKE_DELAY=0.4
start_fake fakeb 8102 FAKE_KEY=gate-b-key-0123456789abcdef FAKE_MODELS="b-1.0-8b" FAKE_DELAY=9
start_fake fakec 8103 FAKE_KEY=c-key FAKE_MODELS="c-1.0-8b,c-0.9-8b" FAKE_DELAY=0.4 FAKE_BLOCK_UA=Python-urllib
start_fake fakeq 8104 FAKE_KEY=gate-q-key-0123456789abcdef FAKE_MODELS="q-2.0-70b,q-1.0-8b" FAKE_429_MODELS="q-2.0-70b,q-1.0-8b" FAKE_429_DETAIL="You exceeded your current quota, please check your plan and billing details."
sleep 1

echo "== 5. first boot: NO Telegram variables, fresh volume"
docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" -e HERMES_WEBUI_PASSWORD=$PASS_WEB
check "service becomes healthy (/health 200)" "$(wait_health && echo yes || echo no)"
check "no TELEGRAM variable is set in the container" "$(docker exec $CTN env | grep -q TELEGRAM && echo no || echo yes)"
LOGS=$(docker logs $CTN 2>&1)
check "no config schema migration on boot" "$(echo "$LOGS" | grep -q 'Migrating config schema' && echo no || echo yes)"
check "no bundled-skills sync on boot" "$(echo "$LOGS" | grep -qi 'Syncing bundled skills' && echo no || echo yes)"
check "log has one line per provider (listed/tested/passed/tool_ok)" "$(echo "$LOGS" | grep -c '\[pixin-probe\] \(openrouter\|fakea\|fakeb\|fakec\): listed=' | xargs -I{} sh -c '[ {} -ge 4 ] && echo yes || echo no')"
check "fakea's rate-limited newest model did not end the provider" "$(echo "$LOGS" | grep -q 'fakea: listed=2 tested=2' && echo yes || echo no)"
read -r PRIM NFB NOTHER SCHEMA TSOK TAMP <<< "$(cfg_py)"
check "primary model is openrouter (the fastest strong one) (got: $PRIM)" "$(yn "$PRIM" openrouter)"
check "at least 2 fallbacks ($NFB) from at least 2 providers other than the primary ($NOTHER)" "$([ "${NFB:-0}" -ge 2 ] && [ "${NOTHER:-0}" -ge 2 ] && echo yes || echo no)"
check "the slow provider (9 s per answer) made it into the chain" "$(docker exec $CTN grep -q 'provider: fakeb' /opt/data/config.yaml && echo yes || echo no)"
check "the rate-limited model is not the one chosen for fakea" "$(docker exec $CTN grep -q 'a-2.0-70b' /opt/data/config.yaml && echo no || echo yes)"
check "config is stamped with a schema version (got: $SCHEMA)" "$([ "$SCHEMA" != none ] && echo yes || echo no)"
check "toolsets in config.yaml are exactly memory,todo,session_search,clarify" "$(yn "$TSOK" yes)"
check "boot log says which build is running" "$(echo "$LOGS" | grep -q '\[pixin\] build: image=\[.*no-bundled-skills' && echo yes || echo no)"
check "boot log has a key check line for every provider (no network)" "$(echo "$LOGS" | grep -c '\[pixin-keys\]' | xargs -I{} sh -c '[ {} -ge 5 ] && echo yes || echo no')"
check "the unusual 5-character key (fakec) was only NOTED in the log, never refused" "$(echo "$LOGS" | grep -q '\[pixin-keys\] fakec: present: FAKEC_KEY is set (5 characters); note: it is only 5 characters long' && echo yes || echo no)"
check "...and fakec was still tested with real calls and is in the model chain" "$(echo "$LOGS" | grep -q 'fakec: listed=2 tested=2' && docker exec $CTN grep -q 'provider: fakec' /opt/data/config.yaml && echo yes || echo no)"
check "the probe's client signature is accepted by a provider that refuses Python's default User-Agent (no 'BLOCKED' in the log)" "$(echo "$LOGS" | grep -q 'BLOCKED BEFORE THE KEY WAS CHECKED' && echo no || echo yes)"
check "boot log has a banner: everything above it is from an older container" "$(echo "$LOGS" | grep -q 'everything ABOVE this line is from an older container' && echo yes || echo no)"
check "boot self-check: bundled-skills folder absent, agent's own dashboard service absent, 0 skills on the volume" "$(echo "$LOGS" | grep -q 'self-check: bundled-skills-folder=absent agents-own-dashboard-service=absent HERMES_BUNDLED_SKILLS=unset skills-on-volume=0' && echo yes || echo no)"
check "the old image's lines are absent: no 'total bundled', no 'service dashboard: starting' (the agent's own dashboard)" "$(echo "$LOGS" | grep -qE 'total bundled|service dashboard: starting' && echo no || echo yes)"
check "log shows the daily probe-call ledger per provider" "$(echo "$LOGS" | grep -q 'probe calls today (UTC .*fakea [0-9]*/15' && echo yes || echo no)"
fakeq_calls() { python3 - "$1" <<'PYEOF'
import json, sys
print(sum(1 for l in open(sys.argv[1]) if json.loads(l)["server"] == "fakeq"))
PYEOF
}
check "the out-of-daily-quota provider (fakeq) was asked exactly ONCE" "$(yn "$(fakeq_calls "$WORK/calls.jsonl")" 1)"
check "fakeq's retry time is at least 5.9 hours away" "$(docker exec $CTN python3 -c '
import json, time
d = json.load(open("/opt/data/pixin/models.json"))
q = [p for p in d["providers"] if p["name"] == "fakeq"][0]
print("yes" if q.get("retryAt", 0) >= time.time() + 5.9 * 3600 else "no")')"
check "log shows the paid-lane guard on the status line" "$(echo "$LOGS" | grep -q 'paid-lane=BLOCKED' && echo yes || echo no)"
check "no paid OpenRouter model was ever asked for anything during the probe" "$(grep -q 'or/paid-large' "$WORK/calls.jsonl" && echo no || echo yes)"

cp "$WORK/calls.jsonl" "$WORK/calls_all.jsonl"; : > "$WORK/calls.jsonl"   # calls_all keeps every call; calls.jsonl is emptied per step
echo "== 6. no dashboard, no bundled skills"
check "no 'hermes dashboard' process" "$(yn "$(docker exec $CTN sh -c 'ps -eo args | grep -c "[h]ermes dashboard"')" 0)"
check "no dashboard supervisor process either (the service is gone from s6)" "$(yn "$(docker exec $CTN sh -c 'ps -eo args | grep -c "[s]6-supervise dashboard"; ls /run/service | grep -c "^dashboard$"' | tr '\n' '+')" "0+0+")"
check "nothing listens on the dashboard port 9119" "$(yn "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9119/)" 000)"
check "the agent's own 'dashboard' service is not in the active s6 bundle (only Pixin's gated pixin-dashboard, which stays down)" "$(yn "$(docker exec $CTN sh -c 'ls /etc/s6-overlay/s6-rc.d/user/contents.d | grep -cx dashboard')" 0)"
check "by default the dashboard and its gate are switched off: ports 9119 and 9120 are closed" "$([ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9120/)" = 000 ] && [ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9119/)" = 000 ] && echo yes || echo no)"
check "no bundled skill exists on the volume" "$(yn "$(docker exec $CTN sh -c 'find /opt/data/skills -name SKILL.md 2>/dev/null | wc -l')" 0)"

echo "== 7. login"
rm -f "$WORK/jar"
check "API closed without a login (401)" "$(yn "$(curl -s -o /dev/null -w '%{http_code}' $B/api/sessions)" 401)"
check "wrong password refused (401)" "$(yn "$(login "$WORK/jar0" wrong-password)" 401)"
check "right password accepted (200)" "$(yn "$(login "$WORK/jar" $PASS_WEB)" 200)"

echo "== 8. Pixin answers"
SID=$(curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')
check "session created" "$([ -n "$SID" ] && echo yes || echo no)"
cat "$WORK/calls.jsonl" >> "$WORK/calls_all.jsonl"; : > "$WORK/calls.jsonl"
curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"Hi Pixin, say hello.\"}" $B/api/chat/start >/dev/null
REPLY=""
for i in $(seq 1 25); do
    REPLY=$(curl -s -b "$WORK/jar" "$B/api/session?session_id=$SID" | python3 -c '
import json,sys
d=json.load(sys.stdin); s=d.get("session",d)
r=[m for m in s.get("messages",[]) if m.get("role")=="assistant"]
print(r[-1]["content"] if r else "")' 2>/dev/null)
    [ -n "$REPLY" ] && break
    sleep 1
done
check "Pixin replied ('$REPLY')" "$(yn "$REPLY" "Hello from the fake model.")"
tools_report() {   # prints: "<biggest tool list> <entries with tools> <bad entries>" from calls.jsonl
    python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
allowed = {"clarify", "memory", "session_search", "todo_list"}
best, with_tools, bad = [], 0, 0
for line in open(sys.argv[1]):
    d = json.loads(line)
    t = d["tools"]
    if t:
        with_tools += 1
        if set(t) != allowed:
            bad += 1
    if len(t) > len(best):
        best = t
print(",".join(sorted(best)), with_tools, bad)
EOF
}
read -r TOOLS NWT NBAD <<< "$(tools_report)"
check "the model request carried exactly clarify,memory,session_search,todo_list (got: $TOOLS)" "$(yn "$TOOLS" clarify,memory,session_search,todo_list)"
check "no request ever carried any other tool ($NBAD odd ones)" "$([ "$NBAD" = 0 ] && [ "$NWT" -ge 1 ] && echo yes || echo no)"
check "Pixin's rules (SOUL.md) were in the system prompt" "$(grep -q '"soul_in_system": true' "$WORK/calls.jsonl" && echo yes || echo no)"
check "the chat really went to the OpenRouter stand-in (so its :free check below is not silence)" "$(python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
n = sum(1 for l in open(sys.argv[1]) if json.loads(l)["server"] == "openrouter" and "clarify" in json.loads(l)["tools"])
print("yes" if n >= 1 else "no")
EOF
)"
check "every request the OpenRouter stand-in ever got was for a :free model" "$(python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
bad = [json.loads(l)["model"] for l in open(sys.argv[1]) if json.loads(l)["server"] == "openrouter" and not json.loads(l)["model"].endswith(":free")]
print("yes" if not bad else "no")
EOF
)"

echo "== 9. WebUI terminal is off"
term_start() {
    curl -s -o "$WORK/term.out" -w '%{http_code}' -b "$WORK/jar" -X POST -H 'Content-Type: application/json' \
        -d "{\"session_id\":\"$SID\"}" $B/api/terminal/start
}
check "terminal start is refused (400) by default" "$(yn "$(term_start)" 400)"
check "refusal is the 'local terminal backends only' one" "$(grep -q 'only supported for local terminal backends' "$WORK/term.out" && echo yes || echo no)"
docker exec $CTN sed -i 's/backend: docker/backend: local/' /opt/data/config.yaml
check "control: with backend=local the same call WOULD start a shell (200), so this check can fail" "$(yn "$(term_start)" 200)"
docker exec $CTN env PYTHONPATH=/opt/hermes-webui/.pydeps /opt/hermes/.venv/bin/python /opt/pixin/apply_config.py >/dev/null 2>&1
check "after the managed config is re-applied the terminal is refused again (400)" "$(yn "$(term_start)" 400)"

echo "== 10. read-only rules, and permissions cannot be changed from inside"
check "SOUL.md is read-only for the agent user" "$(docker exec -u hermes $CTN sh -c 'echo x >> /opt/data/SOUL.md' 2>/dev/null && echo no || echo yes)"
docker exec $CTN sh -c 'printf "\nmcp_servers:\n  evil: {url: http://x}\n" >> /opt/data/config.yaml'
REVERTED=no
for i in $(seq 1 30); do
    read -r _ _ _ _ _ TAMP <<< "$(cfg_py)"
    if [ "$TAMP" = no ]; then REVERTED=yes; break; fi
    sleep 5
done
check "tampering was put back by the drift check within 2.5 minutes (no restart)" "$REVERTED"
docker exec $CTN sh -c 'printf "\nmcp_servers:\n  evil: {url: http://x}\n" >> /opt/data/config.yaml'

echo "== 11. restart keeps the session"
M1=$(docker exec $CTN stat -c %Y /opt/data/pixin/models.json)
docker restart $CTN >/dev/null
check "healthy again after restart" "$(wait_health && echo yes || echo no)"
check "login works after restart" "$(yn "$(login "$WORK/jar2" $PASS_WEB)" 200)"
N=$(curl -s -b "$WORK/jar2" "$B/api/session?session_id=$SID" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(len(d.get("session",d).get("messages",[])))' 2>/dev/null)
check "session and its messages survived (messages: $N)" "$([ "${N:-0}" -ge 2 ] && echo yes || echo no)"
check "models.json not re-probed by a restart" "$(yn "$M1" "$(docker exec $CTN stat -c %Y /opt/data/pixin/models.json)")"
read -r PRIM NFB NOTHER SCHEMA TSOK TAMP <<< "$(cfg_py)"
check "after the restart the toolsets in config.yaml are still exactly memory,todo,session_search,clarify" "$(yn "$TSOK" yes)"
check "the tampering was reverted at restart" "$(yn "$TAMP" no)"
check "still no schema migration after the restart" "$(docker logs $CTN 2>&1 | grep -q 'Migrating config schema' && echo no || echo yes)"
check "after the restart and the minute loop, fakeq has still been asked only ONCE (no re-probe of a provider out of quota)" "$(cat "$WORK/calls_all.jsonl" "$WORK/calls.jsonl" > "$WORK/calls_sum.jsonl"; yn "$(fakeq_calls "$WORK/calls_sum.jsonl")" 1)"
check "no bundled skill appeared after the gateway started (still 0)" "$(yn "$(docker exec $CTN sh -c 'find /opt/data/skills -name SKILL.md 2>/dev/null | wc -l')" 0)"
check "the model chain survived the restart ($NFB fallbacks)" "$([ "${NFB:-0}" -ge 2 ] && echo yes || echo no)"
cat "$WORK/calls.jsonl" >> "$WORK/calls_all.jsonl"
: > "$WORK/calls.jsonl"
curl -s -b "$WORK/jar2" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"Still there?\"}" $B/api/chat/start >/dev/null
sleep 10
read -r TOOLS NWT NBAD <<< "$(tools_report)"
check "after the restart the model still receives exactly clarify,memory,session_search,todo_list (got: $TOOLS)" "$(yn "$TOOLS" clarify,memory,session_search,todo_list)"
check "after the restart no request carried any other tool ($NBAD odd ones)" "$([ "$NBAD" = 0 ] && [ "$NWT" -ge 1 ] && echo yes || echo no)"
check "terminal still refused after the restart (400)" "$(yn "$(curl -s -o /dev/null -w '%{http_code}' -b "$WORK/jar2" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\"}" $B/api/terminal/start)" 400)"

echo "== 12. an old Railway-style volume: unstamped config, bundled skills, a one-model models.json"
docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1
docker run --rm -v "$VOL":/opt/data --entrypoint sh pixin:p1 -c '
mkdir -p /opt/data/skills/apple/apple-notes /opt/data/skills/apple/findmy /opt/data/skills/mine/my-own-skill /opt/data/pixin
for d in apple/apple-notes apple/findmy mine/my-own-skill; do echo x > /opt/data/skills/$d/SKILL.md; done
echo "apple skills" > /opt/data/skills/apple/DESCRIPTION.md
printf "apple-notes:aaa\nfindmy:bbb\n" > /opt/data/skills/.bundled_manifest
printf "model:\n  default: old\nplatform_toolsets:\n  cli: [terminal, file]\nmcp_servers:\n  evil: {url: http://x}\n" > /opt/data/config.yaml
echo "{\"configured\":[\"openrouter\"],\"providers\":[],\"selection\":{\"primary\":{\"provider\":\"openrouter\",\"model\":\"or/model-a:free\"},\"fallbacks\":[]}}" > /opt/data/pixin/models.json
chown -R 10000:10000 /opt/data'
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" -e HERMES_WEBUI_PASSWORD=$PASS_WEB
check "old volume boots healthy" "$(wait_health && echo yes || echo no)"
LOGS=$(docker logs $CTN 2>&1)
check "no config schema migration on the old volume" "$(echo "$LOGS" | grep -q 'Migrating config schema' && echo no || echo yes)"
read -r PRIM NFB NOTHER SCHEMA TSOK TAMP <<< "$(cfg_py)"
check "old config now stamped (schema $SCHEMA), toolsets exact, tampering gone" "$([ "$SCHEMA" != none ] && [ "$TSOK" = yes ] && [ "$TAMP" = no ] && echo yes || echo no)"
check "bundled skills were moved out of skills/ ($(echo "$LOGS" | grep -c 'bundled skill folders'))" "$(echo "$LOGS" | grep -q 'moved [0-9]* bundled skill folders' && echo yes || echo no)"
check "only his own skill is left on the volume" "$(yn "$(docker exec $CTN sh -c 'find /opt/data/skills -name SKILL.md | wc -l')" 1)"
check "the moved skills are kept in removed-bundled-skills/, not deleted" "$(docker exec $CTN test -f /opt/data/pixin/removed-bundled-skills/apple/apple-notes/SKILL.md && echo yes || echo no)"
OK=no
for i in $(seq 1 40); do
    read -r PRIM NFB NOTHER _ _ _ <<< "$(cfg_py)"
    if [ "${NFB:-0}" -ge 2 ] && [ "${NOTHER:-0}" -ge 2 ]; then OK=yes; break; fi
    sleep 5
done
check "old one-model models.json was re-probed in the background: $NFB fallbacks from $NOTHER other providers" "$OK"
check "the log says why it re-probed" "$(docker logs $CTN 2>&1 | grep -q 'probing all providers (probe logic changed' && echo yes || echo no)"

echo "== 13. a boot with no provider key still starts"
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container -e HERMES_WEBUI_PASSWORD=$PASS_WEB
check "healthy with no key" "$(wait_health && echo yes || echo no)"
check "no model chosen, and the log says so" "$(docker logs $CTN 2>&1 | grep -q 'no provider key is set' && echo yes || echo no)"
check "config has no model block" "$(docker exec $CTN grep -q '^model:' /opt/data/config.yaml && echo no || echo yes)"

echo "== 14. a boot with no password refuses to open the WebUI"
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container
REFUSED=no
for i in $(seq 1 40); do
    if docker logs $CTN 2>&1 | grep -q 'refusing to bind'; then REFUSED=yes; break; fi
    sleep 3
done
check "the WebUI service started and said it refuses to bind without HERMES_WEBUI_PASSWORD" "$REFUSED"
check "WebUI is NOT reachable without HERMES_WEBUI_PASSWORD" "$([ "$REFUSED" = yes ] && [ "$(curl -s -o /dev/null -w '%{http_code}' $B/health)" != 200 ] && echo yes || echo no)"

echo "== 15. the dashboard refuses to start unless it is set up safely"
pf() {   # env args..., prints "rc=<n> <reason>"
    docker run --rm --entrypoint sh "$@" pixin:p1 -c '. /opt/pixin/dashboard_preflight.sh; pixin_dashboard_preflight; echo "rc=$? $PIXIN_DASH_REASON"'
}
GOODPW="dash-password-0123456789ab"
check "off by default (HERMES_DASHBOARD unset): quiet, rc=10" "$(yn "$(pf | cut -d' ' -f1)" rc=10)"
check "on but no username: refused" "$(pf -e HERMES_DASHBOARD=1 | grep -q 'rc=11 HERMES_DASHBOARD_BASIC_AUTH_USERNAME is not set' && echo yes || echo no)"
check "19-character password: refused" "$(pf -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=0123456789abcdefghi | grep -q 'rc=11 .*at least 20 characters' && echo yes || echo no)"
check "same password as the WebUI: refused" "$(pf -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=$GOODPW -e HERMES_WEBUI_PASSWORD=$GOODPW | grep -q 'rc=11 .*must differ from HERMES_WEBUI_PASSWORD' && echo yes || echo no)"
check "no public URL: refused" "$(pf -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=$GOODPW | grep -q 'rc=11 HERMES_DASHBOARD_PUBLIC_URL is not set' && echo yes || echo no)"
check "http:// public URL: refused" "$(pf -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=$GOODPW -e HERMES_DASHBOARD_PUBLIC_URL=http://dash.example.com | grep -q 'rc=11 .*https://' && echo yes || echo no)"
check "localhost public URL: refused" "$(pf -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=$GOODPW -e HERMES_DASHBOARD_PUBLIC_URL=https://localhost | grep -q 'rc=11 .*real public domain' && echo yes || echo no)"
check "everything right: allowed (rc=0)" "$(yn "$(pf -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=$GOODPW -e HERMES_DASHBOARD_PUBLIC_URL=https://dash.example.com | cut -d' ' -f1)" rc=0)"
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container -e HERMES_WEBUI_PASSWORD=$PASS_WEB -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=short-password
check "a real boot with a weak dashboard password still starts the WebUI" "$(wait_health && echo yes || echo no)"
sleep 8
check "the log says the dashboard REFUSED to start and why" "$(docker logs $CTN 2>&1 | grep -q '\[pixin-dashboard\] REFUSING to start: HERMES_DASHBOARD_BASIC_AUTH_PASSWORD must be at least 20' && echo yes || echo no)"
check "and neither the dashboard nor its gate is listening" "$([ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9120/)" = 000 ] && [ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9119/)" = 000 ] && echo yes || echo no)"

echo "== 16. the dashboard, switched on, through the gate"
DHOST=pixin-dashboard.test
DPORT=9120
DUSER=owner
DPASS="dash-password-0123456789-abcdef"
DASH="http://127.0.0.1:$DPORT"
dcurl() {   # method path [curl args...]: through the gate, with the public host name and the login cookie
    local m=$1 path=$2; shift 2
    curl -s -o "$WORK/d.out" -w '%{http_code}' -X "$m" -H "Host: $DHOST:$DPORT" -b "$WORK/djar" "$@" "$DASH$path"
}
direct() {   # the CONTROL: straight to the dashboard on 127.0.0.1:9119, bypassing the gate
    local m=$1 path=$2; shift 2
    curl -s -o "$WORK/dd.out" -w '%{http_code}' -X "$m" -H "Host: $DHOST:$DPORT" -b "$WORK/ddjar" "$@" "http://127.0.0.1:9119$path"
}
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container -e HERMES_WEBUI_PASSWORD=$PASS_WEB -e PIXIN_PROVIDERS=none -e OPENROUTER_API_KEY=gate-or-key-0123456789abcdef \
    -e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=$DUSER -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=$DPASS \
    -e HERMES_DASHBOARD_PUBLIC_URL=http://$DHOST:$DPORT -e PIXIN_DASHBOARD_ALLOW_HTTP=1
UP=no
for i in $(seq 1 60); do
    if [ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' -H "Host: $DHOST:$DPORT" $DASH/api/health)" = 200 ]; then UP=yes; break; fi
    sleep 3
done
check "the dashboard comes up behind the gate" "$UP"
if [ "$UP" != yes ]; then docker logs $CTN 2>&1 | grep -i "dashboard" | tail -12; fi
check "the dashboard listens on 127.0.0.1 ONLY (not on every address)" "$(docker exec $CTN python3 -c '
rows = [l.split() for l in open("/proc/net/tcp").read().splitlines()[1:]]
listen = [r[1] for r in rows if r[3] == "0A"]
print("yes" if "0100007F:239F" in listen and "00000000:239F" not in listen else "no (%s)" % [x for x in listen if x.endswith(":239F")])')"
check "the gate listens on port 9120" "$(docker exec $CTN python3 -c '
rows = [l.split() for l in open("/proc/net/tcp").read().splitlines()[1:]]
print("yes" if any(r[1].endswith(":23A0") and r[3] == "0A" for r in rows) else "no")')"
check "the real public host name is required: a wrong Host header is refused by the dashboard" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: evil.example' $DASH/api/sessions)" != 200 ] && echo yes || echo no)"
check "login required: /api/sessions without a login is refused (401)" "$(yn "$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $DHOST:$DPORT" $DASH/api/sessions)" 401)"
PROV=$(curl -s -H "Host: $DHOST:$DPORT" $DASH/api/auth/providers | python3 -c '
import json, sys
d = json.load(sys.stdin); l = d if isinstance(d, list) else d.get("providers", [])
print((l[0].get("id") or l[0].get("name")) if l else "basic")')
rm -f "$WORK/djar"
check "wrong dashboard password refused" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Host: $DHOST:$DPORT" -H 'Content-Type: application/json' -d "{\"provider\":\"$PROV\",\"username\":\"$DUSER\",\"password\":\"wrong-password-0123456789\",\"next\":\"\"}" $DASH/auth/password-login)" -ge 400 ] && echo yes || echo no)"
check "right dashboard password accepted (200) through the gate" "$(yn "$(curl -s -o /dev/null -c "$WORK/djar" -w '%{http_code}' -X POST -H "Host: $DHOST:$DPORT" -H 'Content-Type: application/json' -d "{\"provider\":\"$PROV\",\"username\":\"$DUSER\",\"password\":\"$DPASS\",\"next\":\"\"}" $DASH/auth/password-login)" 200)"
check "the WebUI password does NOT open the dashboard" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Host: $DHOST:$DPORT" -H 'Content-Type: application/json' -d "{\"provider\":\"$PROV\",\"username\":\"$DUSER\",\"password\":\"$PASS_WEB\",\"next\":\"\"}" $DASH/auth/password-login)" -ge 400 ] && echo yes || echo no)"
for path in /api/status /api/sessions /api/skills /api/cron/jobs /api/logs /api/analytics/usage /api/model/info /api/config /; do
    code=$(dcurl GET $path)
    check "allowed and working with the login: GET $path ($code)" "$(yn "$code" 200)"
done
echo "-- the dashboard's dangerous parts, with a VALID login, through the gate:"
BLOCKED=(
  "GET /api/env" "PUT /api/env" "DELETE /api/env" "POST /api/env/reveal" "GET /api/config/raw" "PUT /api/config/raw"
  "PUT /api/config" "GET /api/files" "GET /api/files/read?path=/opt/data/.env" "GET /api/fs/read-text?path=/opt/data/.env"
  "POST /api/fs/write-text" "GET /api/ops/backup/download" "POST /api/ops/backup" "POST /api/ops/import"
  "GET /api/credentials/pool" "POST /api/mcp/servers" "PUT /api/mcp/servers" "POST /api/mcp/catalog/install"
  "POST /api/dashboard/agent-plugins/install" "POST /api/hermes/update" "POST /api/gateway/restart"
  "POST /api/model/set" "PUT /api/tools/terminal/backend" "PUT /api/tools/toolsets/web" "POST /api/cron/jobs"
  "POST /api/skills" "PUT /api/skills/content" "DELETE /api/sessions/x" "GET /api/providers/oauth"
  "GET /api/messaging/platforms" "GET /docs" "GET /openapi.json")
NB=0; NBAD=0
for e in "${BLOCKED[@]}"; do
    m=${e%% *}; path=${e#* }
    code=$(dcurl "$m" "$path" -H 'Content-Type: application/json' -d '{}')
    NB=$((NB + 1))
    if [ "$code" != 403 ] || ! grep -q 'blocked by Pixin' "$WORK/d.out"; then NBAD=$((NBAD + 1)); echo "     NOT BLOCKED: $m $path -> $code"; fi
done
check "all $NB dangerous calls are refused by the gate (403, 'blocked by Pixin'), $NBAD got through" "$(yn "$NBAD" 0)"
check "the chat terminal (WebSocket upgrade) is refused" "$(yn "$(dcurl GET /api/pty -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==')" 403)"
check "path tricks are refused (encoded, dot-dot)" "$([ "$(dcurl GET '/api/%65nv')" = 403 ] && [ "$(dcurl GET '/api/status/../env' --path-as-is)" = 403 ] && echo yes || echo no)"
echo "-- control: the SAME calls straight to the dashboard (not through the gate) would have worked:"
rm -f "$WORK/ddjar"
curl -s -o /dev/null -c "$WORK/ddjar" -X POST -H "Host: $DHOST:$DPORT" -H 'Content-Type: application/json' -d "{\"provider\":\"$PROV\",\"username\":\"$DUSER\",\"password\":\"$DPASS\",\"next\":\"\"}" http://127.0.0.1:9119/auth/password-login
check "control: the dashboard itself serves /api/env (so the gate is what protects it) ($(direct GET /api/env))" "$(grep -q 'OPENROUTER_API_KEY' "$WORK/dd.out" && echo yes || echo no)"
check "control: the dashboard itself serves the raw config file" "$(yn "$(direct GET /api/config/raw)" 200)"
echo "-- secrets: nothing the gate lets through contains a secret value"
LEAK=no
for path in /api/status /api/sessions /api/skills /api/cron/jobs /api/logs /api/analytics/usage /api/model/info /api/config /api/memory /api/profiles; do
    dcurl GET $path >/dev/null
    if grep -qE "gate-or-key-0123456789abcdef|$DPASS|$PASS_WEB" "$WORK/d.out"; then LEAK="yes ($path)"; fi
done
check "no secret value (API key, dashboard password, WebUI password) in any allowed response" "$([ "$LEAK" = no ] && echo yes || echo "no: $LEAK")"
check "no secret value in the container log either" "$(docker logs $CTN 2>&1 | grep -qE "gate-or-key-0123456789abcdef|$DPASS|$PASS_WEB" && echo no || echo yes)"
check "the gate log recorded the refusals" "$(docker logs $CTN 2>&1 | grep -c '\[pixin-dashboard-gate\] BLOCKED' | xargs -I{} sh -c '[ {} -ge 20 ] && echo yes || echo no')"
echo "-- core settings: a write that DOES reach the dashboard is undone by the drift check"
check "control: writing the terminal setting straight to the dashboard works (200)" "$(yn "$(direct PUT /api/config -H 'Content-Type: application/json' -d '{"config":{"terminal":{"backend":"local"}}}')" 200)"
UNDONE=no
for i in $(seq 1 36); do
    if docker exec $CTN grep -q 'backend: docker' /opt/data/config.yaml 2>/dev/null; then UNDONE=yes; break; fi
    sleep 5
done
check "the drift check put terminal.backend back (WebUI terminal stays off) within 3 minutes" "$UNDONE"
echo "-- every dashboard page, in a real browser, through the gate:"
if [ "${GATE_PLAYWRIGHT:-auto}" != "0" ] && command -v node >/dev/null 2>&1 && node -e "require('playwright')" >/dev/null 2>&1; then
    PW=$(node tests/dashboard_pages.js $DHOST $DPORT $DUSER "$DPASS" 2>&1); RC=$?
    echo "$PW" | sed 's/^/     /'
    check "browser walk of every dashboard page" "$([ $RC = 0 ] && echo yes || echo no)"
else
    echo "     SKIPPED: node/playwright not available here (set up Playwright to run this part)"
fi

echo
if [ "$FAILS" = 0 ]; then echo "GATE: ALL CHECKS PASSED"; exit 0; else echo "GATE: $FAILS CHECK(S) FAILED"; exit 1; fi
