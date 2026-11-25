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
# no bundled skills; the agent's own dashboard can never start (even with HERMES_DASHBOARD=1, and even in an image
# that still contains it); WebUI terminal off; login; Pixin replies with exactly the four tools; every
# request to the OpenRouter stand-in is for a :free model; permission tampering reverted (within a minute and at
# restart); a restart keeps the session; an old Railway-style volume is cleaned up and re-probed; boots with no key
# or no password. Section 21 (also: the website's result is used only when it uses the SAME key as Pixin, compared by fingerprint; both log the same 6-character fingerprint):  the REAL site probes the stand-in providers and Pixin reuses its result (read-only through the door) and tests only tool calls. Section 19: a model that invents tool names (HTTP 400) does not lose the reply and is not stopped. Section 20: PIXIN_RUN_ONCE=chain / probe. Section 18: a tokens-per-minute 429 on the primary model makes Hermes answer from the next model. Section 17: PIXIN_RUN_ONCE runs the coverage job / the voice check once at boot (marker, budgets, log). Section 16 runs the REAL Pixels Dojo site (the commit pinned in scripts/site-commit.txt) next to the real
# container, with a scripted fake model that calls Pixin's tools: ten tools exactly, "where do I get Clayum" answered
# from game_lookup with named sources, a draft created and proven invisible to the public, a publish attempt refused by the
# tool and by the door, the coverage job run, no secret in logs or config.
#   SITE_REPO_URL=<git url or path>  where to fetch the site (default: GitHub)    SITE_NODE_MODULES=<dir>  reuse installed modules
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
want = ["memory", "session_search", "clarify", "pixin"]
ts_ok = all(v == want for v in (c.get("platform_toolsets") or {}).values()) and c.get("toolsets") == want and bool(c.get("platform_toolsets"))
tampered = "evil" in (c.get("mcp_servers") or {})
print(prim, len(fb), len(set(fb) - {prim}), c.get("_config_version", "none"), "yes" if ts_ok else "no", "yes" if tampered else "no")'
}

echo "== 1. unit tests"
if [ -n "${SKIP_UNIT:-}" ]; then echo "  (SKIP_UNIT: development run, NOT a pass)"; elif python3 -W error::ResourceWarning -m unittest discover -s tests >"$WORK/unit.log" 2>&1; then ok "unit tests ($(grep -E '^Ran' "$WORK/unit.log"))"; else bad "unit tests"; tail -25 "$WORK/unit.log"; fi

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
OUT=$(IMG_RUN 'mkdir -p /tmp/h/pixin && echo "{\"selection\":{\"primary\":{\"provider\":\"groq\",\"model\":\"m\"},\"fallbacks\":[{\"provider\":\"gemini\",\"model\":\"m\"},{\"provider\":\"nvidia\",\"model\":\"m\"},{\"provider\":\"openrouter\",\"model\":\"m:free\"},{\"provider\":\"cerebras\",\"model\":\"m\"},{\"provider\":\"mistral\",\"model\":\"m\"},{\"provider\":\"cloudflare\",\"model\":\"@cf/m\"}]}}" > /tmp/h/pixin/models.json && /opt/hermes/.venv/bin/python /opt/pixin/apply_config.py >/dev/null && cd /opt/hermes && /opt/hermes/.venv/bin/python /t/in_image_checks.py managed' 2>&1); RC=$?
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
 {"name":"fakeq","kind":"openai","baseUrl":"http://127.0.0.1:8104/v1","keyEnv":"FAKEQ_KEY","agent":{"provider":"fakeq","custom":true}}],
 "roles":{"chat":{"prefer":[],"exclude":["c-0.9"]},"writer":{"prefer":[],"long_exclude":["c-0.9"]},"checker":{"max_tier":0,"exclude":["c-0.9"]},"reader":{"spread":2,"exclude":["c-0.9"]}}}
EOF
: > "$WORK/calls.jsonl"
start_fake openrouter 8100 FAKE_BADTOOL_FLAG="$WORK/flag-badtool" FAKE_HANG_FLAG="$WORK/flag-hang" FAKE_429_FLAG="$WORK/flag-openrouter" FAKE_KEY=gate-or-key-0123456789abcdef FAKE_OPENROUTER=1 FAKE_MODELS="or/model-a:free,or/model-b:free,or/paid-large"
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
check "toolsets in config.yaml are exactly memory,session_search,clarify,pixin" "$(yn "$TSOK" yes)"
check "boot log says which build is running" "$(echo "$LOGS" | grep -q '\[pixin\] build: image=\[.*no-bundled-skills' && echo yes || echo no)"
check "boot log has a key check line for every provider (no network)" "$(echo "$LOGS" | grep -c '\[pixin-keys\]' | xargs -I{} sh -c '[ {} -ge 5 ] && echo yes || echo no')"
check "the unusual 5-character key (fakec) was only NOTED in the log, never refused" "$(echo "$LOGS" | grep -q '\[pixin-keys\] fakec: present: FAKEC_KEY is set (5 characters, fingerprint [0-9a-f]\{6\}); note: it is only 5 characters long' && echo yes || echo no)"
check "...and fakec was still tested with real calls and is in the model chain" "$(echo "$LOGS" | grep -q 'fakec: listed=2 tested=2' && docker exec $CTN grep -q 'provider: fakec' /opt/data/config.yaml && echo yes || echo no)"
check "the probe's client signature is accepted by a provider that refuses Python's default User-Agent (no 'BLOCKED' in the log)" "$(echo "$LOGS" | grep -q 'BLOCKED BEFORE THE KEY WAS CHECKED' && echo no || echo yes)"
check "the boot-time prune ran (S6_STAGE2_HOOK) and reported" "$(echo "$LOGS" | grep -q '\[pixin\] stage2-prune:' && echo yes || echo no)"
check "boot log has a banner: everything above it is from an older container" "$(echo "$LOGS" | grep -q 'everything ABOVE this line is from an older container' && echo yes || echo no)"
check "boot self-check: bundled-skills folder absent, agent's own dashboard service absent, 0 skills on the volume" "$(echo "$LOGS" | grep -q 'self-check: bundled-skills-folder=absent agents-own-dashboard-service=absent agents-own-dashboard-running=no HERMES_BUNDLED_SKILLS=unset HERMES_DASHBOARD-seen-by-services=no skills-on-volume=0' && echo yes || echo no)"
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
check "the agent's own 'dashboard' service is not in the active s6 bundle" "$(yn "$(docker exec $CTN sh -c 'ls /etc/s6-overlay/s6-rc.d/user/contents.d | grep -cx dashboard')" 0)"
check "nothing listens on 9120 either (Pixin has no second web door)" "$([ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9120/)" = 000 ] && echo yes || echo no)"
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
allowed = {"clarify", "memory", "session_search", "mcp__pixin__wiki_search", "mcp__pixin__wiki_read",
           "mcp__pixin__game_lookup", "mcp__pixin__wiki_create_draft", "mcp__pixin__list_my_drafts", "mcp__pixin__draft_x_post", "mcp__pixin__pixin_status"}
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
check "the model request carried exactly the ten tools: clarify,memory,session_search + the five wiki tools + draft_x_post + pixin_status (got: $TOOLS)" "$(yn "$TOOLS" clarify,mcp__pixin__draft_x_post,mcp__pixin__game_lookup,mcp__pixin__list_my_drafts,mcp__pixin__pixin_status,mcp__pixin__wiki_create_draft,mcp__pixin__wiki_read,mcp__pixin__wiki_search,memory,session_search)"
check "no request ever carried any other tool ($NBAD odd ones)" "$([ "$NBAD" = 0 ] && [ "$NWT" -ge 1 ] && echo yes || echo no)"
PROMPT=$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
r = [x for x in rows if "clarify" in x["tools"]][-1]
t = lambda n: int(round(n / 4.0))
print(t(r["system_chars"]), t(r["tools_chars"]), t(r["body_chars"]))
PYEND
)
read -r PT_SYS PT_TOOLS PT_BODY <<< "$PROMPT"
echo "  INFO  every model call carries about $PT_BODY tokens (system prompt $PT_SYS incl. SOUL.md, tool definitions $PT_TOOLS; characters/4). Measured: 7061 before the trim, 6022 after the trim with todo, see the commit."
check "the prompt stays small: under 5,950 estimated tokens per call (got $PT_BODY; a small free tier limits tokens per minute)" "$([ "${PT_BODY:-99999}" -lt 5950 ] && echo yes || echo no)"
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

echo "== 8b. today's date on every turn (plugin) and a release that changes SOUL.md: stored prompts cleared, chat history kept (real Hermes)"
TODAY_SA=$(TZ=Africa/Johannesburg date '+%A %-d %B %Y')
check "the date plugin pixin-clock is installed read-only on the volume and enabled in config.yaml" "$(docker exec $CTN sh -c 'test -f /opt/data/plugins/pixin-clock/plugin.yaml && ! su hermes -s /bin/sh -c "test -w /opt/data/plugins/pixin-clock/__init__.py" && grep -q "pixin-clock" /opt/data/config.yaml && grep -q "write_approval: false" /opt/data/config.yaml && echo yes || echo no')"
check "every model request of the first chat carried the date line for today in South Africa ($TODAY_SA), added to the user message by the plugin" "$(python3 - "$WORK/calls.jsonl" "$TODAY_SA" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
turns = [r for r in rows if r.get("tools")]
print("yes" if turns and all(r.get("date_line") == sys.argv[2] for r in turns) else "no")
EOF
)"
state_counts() {   # sessions, sessions with a stored prompt, sessions with a stored tool list, messages
    docker exec -i $CTN /opt/hermes/.venv/bin/python - <<'EOF'
import sqlite3
c = sqlite3.connect("file:/opt/data/state.db?mode=ro", uri=True)
rows = c.execute("SELECT system_prompt_hash, tool_names FROM sessions").fetchall()
print(len(rows), sum(1 for r in rows if r[0]), sum(1 for r in rows if r[1]), c.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
EOF
}
read -r S_N S_P S_T S_M <<< "$(state_counts)"
echo "  INFO  Hermes state before the release: $S_N chat(s), $S_P with a stored prompt, $S_T with a stored tool list, $S_M message(s)"
check "Hermes stored the system prompt of the chat in its own database (so an old chat would keep an old SOUL.md)" "$([ "${S_N:-0}" -ge 1 ] && [ "${S_P:-0}" -ge 1 ] && [ "${S_M:-0}" -ge 2 ] && echo yes || echo no)"
docker exec -u root $CTN sh -c 'echo "GATE-SOUL-MARKER: this line was added by the gate to simulate a release that changes SOUL.md." >> /opt/pixin/SOUL.md'
docker restart $CTN >/dev/null
check "Pixin is healthy again after the simulated release" "$(wait_health && echo yes || echo no)"
login "$WORK/jar" $PASS_WEB >/dev/null
read -r A_N A_P A_T A_M <<< "$(state_counts)"
echo "  INFO  Hermes state after the boot: $A_N chat(s), $A_P with a stored prompt, $A_T with a stored tool list, $A_M message(s)"
check "the boot said it cleared the stored prompts and kept the history ('[pixin-prompt] ... chat history kept')" "$(docker logs $CTN 2>&1 | grep -q '\[pixin-prompt\] SOUL.md, tools or plugin changed: cleared the stored system prompt and tool list of [1-9][0-9]* chat(s); chat history kept' && echo yes || echo no)"
check "after the boot no chat has a stored prompt or tool list (only those two were cleared) and not one message or chat was lost" "$([ "$A_N" = "$S_N" ] && [ "$A_P" = 0 ] && [ "$A_T" = 0 ] && [ "$A_M" = "$S_M" ] && echo yes || echo no)"
: > "$WORK/calls.jsonl"
curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"Still there after the release?\"}" $B/api/chat/start >/dev/null
for i in $(seq 1 40); do grep -q . "$WORK/calls.jsonl" 2>/dev/null && break; sleep 1; done
sleep 3
check "the OLD chat now gets the NEW SOUL.md on its next message (the marker line is in the system prompt of the request) and still has the date line" "$(python3 - "$WORK/calls.jsonl" "$TODAY_SA" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
turns = [r for r in rows if r.get("tools")]
print("yes" if turns and all(r.get("soul_marker") and r.get("date_line") == sys.argv[2] for r in turns) else "no")
EOF
)"
check "the manual files are in the WebUI file panel: 'Pixin manual.md' (manual + how-to-fix, this release's number, the 04:30 time and the help groups) and 'Pixin SOUL.md', all read-only for the agent" "$(docker exec $CTN sh -c 'W=/opt/data/workspace; grep -q "Written for release" "$W/Pixin manual.md" && grep -q "04:30" "$W/Pixin manual.md" && grep -q "help amas" "$W/Pixin manual.md" && grep -q "# How to fix Pixin without Claude chat" "$W/Pixin manual.md" && grep -q "REPORT FIRST" "$W/Pixin manual.md" && test -f "$W/Pixin SOUL.md" && ! su hermes -s /bin/sh -c "test -w \"$W/Pixin manual.md\" || test -w \"$W/Pixin SOUL.md\"" && echo yes || echo no')"
check "'Pixin SOUL.md' is made again at every boot: after the simulated release it holds the new line (and the same text SOUL.md has)" "$(docker exec $CTN sh -c 'grep -q "GATE-SOUL-MARKER" "/opt/data/workspace/Pixin SOUL.md" && tail -n +3 "/opt/data/workspace/Pixin SOUL.md" | cmp -s - /opt/data/SOUL.md && echo yes || echo no')"
check "the short manual and the short guide are on the volume for the status tool, and each fits in one answer" "$(docker exec $CTN sh -c 'test -s /opt/data/pixin/manual-short.txt && test -s /opt/data/pixin/fix-short.txt && [ $(wc -c < /opt/data/pixin/manual-short.txt) -lt 3000 ] && [ $(wc -c < /opt/data/pixin/fix-short.txt) -lt 3000 ] && echo yes || echo no')"
read -r B_N B_P B_T B_M <<< "$(state_counts)"
check "the chat history is still all there and grew (before the release $S_M messages, now $B_M); the chat has a rebuilt stored prompt again ($B_P)" "$([ "$B_N" = "$S_N" ] && [ "${B_M:-0}" -gt "${S_M:-0}" ] && [ "${B_P:-0}" -ge 1 ] && echo yes || echo no)"
docker exec -u root $CTN sh -c 'sed -i "/GATE-SOUL-MARKER/d" /opt/pixin/SOUL.md'
docker restart $CTN >/dev/null
wait_health >/dev/null
login "$WORK/jar" $PASS_WEB >/dev/null
check "a boot with NOTHING changed leaves the chats' stored prompts alone (the marker is gone again, so this boot DID change SOUL.md; the next one does not)" "$(docker logs $CTN 2>&1 | grep -c '\[pixin-prompt\]' | grep -qE '^[2-9]' && echo yes || echo no)"
curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"One more message so the chat has its prompt again.\"}" $B/api/chat/start >/dev/null
for i in $(seq 1 30); do read -r _ P_NOW _ _ <<< "$(state_counts)"; [ "${P_NOW:-0}" -ge 1 ] && break; sleep 2; done
docker restart $CTN >/dev/null
wait_health >/dev/null
login "$WORK/jar" $PASS_WEB >/dev/null
read -r C_N C_P C_T C_M <<< "$(state_counts)"
check "an unchanged boot keeps the stored prompt (log says 'unchanged', the chat still has its prompt)" "$(docker logs $CTN 2>&1 | grep -q '\[pixin-prompt\] SOUL.md, tools and plugin unchanged' && [ "${C_P:-0}" -ge 1 ] && echo yes || echo no)"
[ -n "${GATE_STOP_AFTER_8B:-}" ] && { echo "(GATE_STOP_AFTER_8B: stopped after 8b)"; exit 1; }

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
check "after the restart the toolsets in config.yaml are still exactly memory,session_search,clarify,pixin" "$(yn "$TSOK" yes)"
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
check "after the restart the model still receives exactly the ten tools: clarify,memory,session_search + the five wiki tools + draft_x_post + pixin_status (got: $TOOLS)" "$(yn "$TOOLS" clarify,mcp__pixin__draft_x_post,mcp__pixin__game_lookup,mcp__pixin__list_my_drafts,mcp__pixin__pixin_status,mcp__pixin__wiki_create_draft,mcp__pixin__wiki_read,mcp__pixin__wiki_search,memory,session_search)"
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

echo "== 15. the agent's own admin dashboard can NEVER start, even with HERMES_DASHBOARD=1"
# (a) the normal image, started the way it was when the dashboard came up on port 9119 by itself
check_never_starts() {   # label
    sleep 12
    check "$1: nothing listens on 9119 (the agent's dashboard) or 9120" "$([ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9119/)" = 000 ] && [ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:9120/)" = 000 ] && echo yes || echo no)"
    check "$1: no 'hermes dashboard' process, no dashboard supervisor, no dashboard in /run/service" "$(yn "$(docker exec $CTN sh -c 'ps -eo args | grep -cE "[h]ermes dashboard|[s]6-supervise (pixin-)?dashboard"; ls /run/service | grep -cE "^(pixin-)?dashboard"' | tr '\n' '+')" "0+0+")"
    L=$(docker logs $CTN 2>&1)
    check "$1: the log has none of the dashboard's start-up lines (HERMES_DASHBOARD_READY, anything on :9119, 'service dashboard: starting'); the WebUI's own lines on :8787 are fine" "$(echo "$L" | grep -qE 'HERMES_DASHBOARD_READY|:9119|service dashboard: starting' && echo no || echo yes)"
    check "$1: no 'Syncing bundled skills' / 'total bundled' in the log" "$(echo "$L" | grep -qE 'Syncing bundled skills|total bundled' && echo no || echo yes)"
    check "$1: the self-check line says ABSENT / no / 0" "$(echo "$L" | grep -q 'self-check: bundled-skills-folder=absent agents-own-dashboard-service=absent agents-own-dashboard-running=no HERMES_BUNDLED_SKILLS=unset HERMES_DASHBOARD-seen-by-services=no skills-on-volume=0' && echo yes || echo no)"
    check "$1: no bundled skill on the volume" "$(yn "$(docker exec $CTN sh -c 'find /opt/data/skills -name SKILL.md 2>/dev/null | wc -l')" 0)"
}
DASHVARS=(-e HERMES_DASHBOARD=1 -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=owner -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=dash-password-0123456789-abcdef
          -e HERMES_DASHBOARD_PUBLIC_URL=https://dash.example.com)
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
start_container -e HERMES_WEBUI_PASSWORD=$PASS_WEB -e PIXIN_PROVIDERS=none "${DASHVARS[@]}"
check "(normal image, HERMES_DASHBOARD=1 and dashboard variables set) the WebUI still comes up" "$(wait_health && echo yes || echo no)"
check_never_starts "normal image"
check "(normal image) the WebUI is unchanged: login works (200)" "$(yn "$(login "$WORK/jarx" $PASS_WEB)" 200)"

# (b) an image that STILL CONTAINS the agent's dashboard service and its bundled skills, as Railway's container did
#     (a platform that does not apply deleted files from image layers). The boot-time prune must remove them anyway.
BASE_IMG=$(grep -oE 'nousresearch/hermes-agent:v[0-9.]+@sha256:[0-9a-f]{64}' Dockerfile | head -1)
mkdir -p "$WORK/undeleted"
cat > "$WORK/undeleted/Dockerfile" <<EOF
FROM $BASE_IMG AS base
FROM pixin:p1
USER root
COPY --from=base /opt/hermes/skills /opt/hermes/skills
COPY --from=base /etc/s6-overlay/s6-rc.d/dashboard /etc/s6-overlay/s6-rc.d/dashboard
RUN touch /etc/s6-overlay/s6-rc.d/user/contents.d/dashboard
EOF
if docker build -q -t pixin:undeleted "$WORK/undeleted" >"$WORK/undeleted.log" 2>&1; then ok "built a variant image that still contains the agent's dashboard service and its bundled skills"; else bad "build the 'undeleted' variant image"; tail -5 "$WORK/undeleted.log"; fi
check "the variant really contains them (control: so the next checks can fail)" "$(yn "$(docker run --rm --entrypoint sh pixin:undeleted -c 'ls -d /opt/hermes/skills /etc/s6-overlay/s6-rc.d/dashboard /etc/s6-overlay/s6-rc.d/user/contents.d/dashboard 2>/dev/null | wc -l')" 3)"
docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1
docker run -d --name "$CTN" --network host -v "$VOL":/opt/data -e HERMES_WEBUI_PASSWORD=$PASS_WEB -e PIXIN_PROVIDERS=none "${DASHVARS[@]}" pixin:undeleted >/dev/null
check "(variant that still has them, HERMES_DASHBOARD=1) the WebUI still comes up" "$(wait_health && echo yes || echo no)"
check "the boot-time prune said what it removed" "$(docker logs $CTN 2>&1 | grep -q '\[pixin\] stage2-prune: removed at boot: agent-dashboard-service dashboard-in-active-bundle bundled-skills-folder HERMES_DASHBOARD-variable' && echo yes || echo no)"
check_never_starts "variant that still has them"
docker rmi -f pixin:undeleted >/dev/null 2>&1

echo "== 16. the wiki door: the REAL site (pinned commit) next to the real container, a scripted fake model calls Pixin's wiki tools"
SITE_COMMIT=$(tr -d ' \n' < scripts/site-commit.txt)
SITE_PORT=3300
SB=http://127.0.0.1:$SITE_PORT
DOOR_TOKEN="gate-door-token-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"   # 48+ characters, random per run
SITE_DIR="$WORK/site"
SITE_RUN="$WORK/site-run"
SITE_OK=no
git clone -q "${SITE_REPO_URL:-https://github.com/PixelsDojo/pixelsdojo}" "$SITE_DIR" >"$WORK/site-clone.log" 2>&1 \
    && { git -C "$SITE_DIR" checkout -q "$SITE_COMMIT" >>"$WORK/site-clone.log" 2>&1 \
         || { git -C "$SITE_DIR" fetch -q origin "$SITE_COMMIT" >>"$WORK/site-clone.log" 2>&1 && git -C "$SITE_DIR" checkout -q "$SITE_COMMIT" >>"$WORK/site-clone.log" 2>&1; }; } \
    && [ "$(git -C "$SITE_DIR" rev-parse HEAD)" = "$SITE_COMMIT" ] && SITE_OK=yes
check "the site is checked out at the pinned commit $SITE_COMMIT" "$SITE_OK"
if [ "$SITE_OK" = yes ]; then
    if [ -n "${SITE_NODE_MODULES:-}" ]; then ln -s "$SITE_NODE_MODULES" "$SITE_DIR/node_modules"; else (cd "$SITE_DIR" && npm ci >"$WORK/site-npm.log" 2>&1); fi
    (cd "$SITE_DIR" && npx tsc -p companion/tsconfig.json >"$WORK/site-build.log" 2>&1)
    mkdir -p "$SITE_RUN"
    (cd "$SITE_RUN" && env -i PATH="$PATH" HOME="$SITE_RUN" PORT=$SITE_PORT NODE_ENV=development SESSION_SECRET=gate-session COMPANION_ENABLED=true \
        DATABASE_PATH="$SITE_RUN/pixels-assistant.db" PIXELS_SERVER=http://127.0.0.1:9 PIXELS_SERVER_URL=http://127.0.0.1:9 NEWS_FEED_URL=http://127.0.0.1:9/feed \
        PIXIN_WIKI_TOKEN="$DOOR_TOKEN" PIXIN_PAGE_IMAGES_DIR="$SITE_RUN/page-images" node "$SITE_DIR/server.js" >"$WORK/site.log" 2>&1 &
     echo $! > "$WORK/site.pid")
    FAKE_PIDS="$FAKE_PIDS $(cat "$WORK/site.pid")"
    for i in $(seq 1 100); do grep -q 'Server running on port' "$WORK/site.log" && grep -q '\[companion\] catalog startup check took' "$WORK/site.log" && break; sleep 2; done
    sleep 2
fi
check "the real site started with the door mounted" "$(grep -q '\[pixin-door\] mounted at /api/pixin' "$WORK/site.log" 2>/dev/null && echo yes || echo no)"
node_sql() {   # sql [params as JSON array] -> prints rows as JSON, using the site's own sqlite3 module
    (cd "$SITE_DIR" && node -e '
const sqlite3 = require("sqlite3"); const db = new sqlite3.Database(process.argv[1]);
db.all(process.argv[2], JSON.parse(process.argv[3] || "[]"), (e, rows) => { console.log(e ? "ERR " + e.message : JSON.stringify(rows)); db.close(); });' "$SITE_RUN/pixels-dojo.db" "$1" "${2:-[]}")
}
node_sql "INSERT INTO pages (slug, title, content, category, difficulty, summary, author_id, status, created_at, updated_at) VALUES ('farming-basics', 'Farming basics', '<h2>Soil</h2><p>Plant seeds in soil and water them every day so that they grow.</p>', 'Farming', 'Beginner', 'How farming works.', (SELECT id FROM users WHERE username = 'lizzysims'), 'published', datetime('now'), datetime('now'))" >/dev/null
node_sql "INSERT INTO pages (slug, title, content, category, difficulty, summary, author_id, status, created_at, updated_at) VALUES ('human-draft-gate', 'HUMANGATE secret plan', '<h2>Plan</h2><p>HUMANGATE is not public.</p>', 'Farming', 'Beginner', 'A human draft.', (SELECT id FROM users WHERE username = 'lizzysims'), 'draft', datetime('now'), datetime('now'))" >/dev/null
door() {   # method path [json body] -> "<http code> <body>"
    local m=$1 p=$2 b=${3:-}
    if [ -n "$b" ]; then curl -s -m 30 -X "$m" -H "Authorization: Bearer $DOOR_TOKEN" -H 'Content-Type: application/json' -d "$b" -w ' %{http_code}' "$SB/api/pixin$p"
    else curl -s -m 30 -X "$m" -H "Authorization: Bearer $DOOR_TOKEN" -w ' %{http_code}' "$SB/api/pixin$p"; fi
}
code_of() { echo "${1##* }"; }
check "the door answers with the token (200) and refuses without it (401)" "$([ "$(code_of "$(door GET /health)")" = 200 ] && [ "$(curl -s -o /dev/null -w '%{http_code}' $SB/api/pixin/health)" = 401 ] && echo yes || echo no)"
SUG_BAD=$(code_of "$(door POST /wiki/suggestions '{"slug":"no-such-page","kind":"summary","summary":"A summary that is long enough to pass the length rule.","reason":"gate check of the route"}')")
SUG_LIST=$(door GET /wiki/suggestions)
check "suggested edits: the real site's door stores them as pending only (unknown page 404, bad shape 400, list 200, no token 401, DELETE 405)" "$([ "$SUG_BAD" = 404 ] && [ "$(code_of "$(door POST /wiki/suggestions '{"kind":"nope"}')")" = 400 ] && [ "$(code_of "$SUG_LIST")" = 200 ] && [ "$(curl -s -o /dev/null -w '%{http_code}' $SB/api/pixin/wiki/suggestions)" = 401 ] && [ "$(code_of "$(door DELETE /wiki/suggestions)")" = 405 ] && echo yes || echo no)"
check "site on IPv4: / /login /merch /api/companion/health answer, /admin is closed to visitors" "$(
    ok=yes
    for pth in / /login /merch /api/companion/health; do c=$(curl -s -o /dev/null -m 30 -w '%{http_code}' "$SB$pth"); [ "$c" = 200 ] || ok="no($pth=$c)"; done
    c=$(curl -s -o /dev/null -m 30 -w '%{http_code}' "$SB/admin"); { [ "$c" = 302 ] || [ "$c" = 403 ] || [ "$c" = 401 ]; } || ok="no(admin=$c)"
    echo "$ok" | sed 's/^no.*/no/')"
check "the Discord bot code still runs with the site (it reaches its login; with no token the login is refused, exactly as before)" "$(grep -qE 'Discord bot starting|DiscordjsError \[TokenInvalid\]|Discord bot logged in' "$WORK/site.log" && echo yes || echo no)"

docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" -e HERMES_WEBUI_PASSWORD=$PASS_WEB -e PIXIN_WIKI_TOKEN="$DOOR_TOKEN" -e PIXIN_WIKI_BASE_URL=$SB
check "Pixin (with the door variables) becomes healthy" "$(wait_health && echo yes || echo no)"
check "the door is reachable from inside the container with its variables" "$(docker exec $CTN /opt/hermes/.venv/bin/python -c '
import sys; sys.path.insert(0, "/opt/pixin")
from door_client import DoorClient
h = DoorClient().health()
print("yes" if h.get("ok") and h.get("game_lookup") else "no")' 2>/dev/null || echo no)"
check "config.yaml names the MCP server with \${VAR} references and never holds the token value" "$(docker exec $CTN sh -c "grep -q 'PIXIN_WIKI_TOKEN: \${PIXIN_WIKI_TOKEN}' /opt/data/config.yaml && ! grep -q '$DOOR_TOKEN' /opt/data/config.yaml && echo yes || echo no")"
login "$WORK/jar16" $PASS_WEB >/dev/null
SID=$(curl -s -b "$WORK/jar16" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')
session_info() {   # jar sid -> "<count of non-empty assistant replies>|<last one>"
    curl -s -b "$1" "$B/api/session?session_id=$2" | python3 -c '
import json, sys
d = json.load(sys.stdin); s = d.get("session", d)
r = [m["content"] for m in s.get("messages", []) if m.get("role") == "assistant" and isinstance(m.get("content"), str) and m["content"].strip()]
print("%d|%s" % (len(r), r[-1].replace("\n", " / ") if r else ""))' 2>/dev/null
}
ask_pixin() {   # message -> final reply (waits for a new reply)
    local before now i
    before=$(session_info "$WORK/jar16" "$SID"); before=${before%%|*}
    curl -s -b "$WORK/jar16" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"$1\"}" $B/api/chat/start >/dev/null
    for i in $(seq 1 60); do
        now=$(session_info "$WORK/jar16" "$SID")
        [ "${now%%|*}" -gt "${before:-0}" ] 2>/dev/null && break
        sleep 1
    done
    echo "${now#*|}"
}
: > "$WORK/calls.jsonl"
R=$(ask_pixin "GATE-CLAYUM where do I get Clayum?")
check "'where do I get Clayum' is answered from game_lookup: Clayum Matrix, mined ('$R')" "$(echo "$R" | grep -q 'Clayum Matrix' && echo "$R" | grep -qi 'mined' && echo yes || echo no)"
check "the answer came with named sources (Sources: catalog: Clayum Matrix) and no language model wrote it (the tool result says so)" "$(python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
t = [r["last_tool_text"] for r in rows if r.get("last_tool_text")]
print("yes" if t and "Sources: catalog: Clayum Matrix" in t[-1] and "Clayum Matrix" in t[-1] else "no")
EOF
)"
check "his reply stays short (at most 3 lines, 300 characters) and the tool result given to the model (with the agent's own safety wrapper) is under 1,500 characters" "$(python3 - "$WORK/calls.jsonl" "$R" <<'EOF'
import json, sys
reply = sys.argv[2].replace(" / ", "\n")
rows = [json.loads(l) for l in open(sys.argv[1])]
sizes = [n for r in rows for n in r.get("tool_result_chars", [])]
print("yes" if len(reply) <= 300 and len([l for l in reply.splitlines() if l.strip()]) <= 3 and sizes and max(sizes) < 1500 else "no")
EOF
)"
read -r TOOLS NWT NBAD <<< "$(tools_report)"
check "with the wiki tools on, every model request carried exactly the ten tools (got: $TOOLS; $NBAD odd requests)" "$([ "$NBAD" = 0 ] && [ "$NWT" -ge 1 ] && [ "$(echo "$TOOLS" | tr ',' '\n' | wc -l)" = 10 ] && echo yes || echo no)"
R=$(ask_pixin "GATE-NOW what day is it today?")
check "pixin_now through the real tool path: the answer starts with today's date in South Africa ('$R')" "$(echo "$R" | grep -q "\[Now: .* $(TZ=Africa/Johannesburg date +%Y), " && echo yes || echo no)"
R=$(ask_pixin "GATE-STATUS how are you, is anything wrong?")
check "pixin_status (section doctor) through the real tool path: today's date, then the plain health check, read-only ('$R')" "$(echo "$R" | grep -q '\[Now: ' && echo "$R" | grep -q 'Hi Lizzy, it is' && echo yes || echo no)"
check "the status tool's output holds no token and no key (the door token, the WebUI password, any provider key)" "$(python3 - "$WORK/calls.jsonl" "$DOOR_TOKEN" "$PASS_WEB" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
text = " ".join(r.get("last_tool_text") or "" for r in rows)
bad = [k for k in sys.argv[2:] if k and k in text] + [k for k in ("gate-or-key", "gate-a-key", "gate-b-key", "gate-q-key") if k in text]
print("yes" if "Hi Lizzy, it is" in text and not bad else "no")
EOF
)"
R=$(ask_pixin "GATE-MANUAL show me the manual")
check "pixin_status (section manual) through the real tool path: the short manual, today's date first ('${R:0:90}...')" "$(echo "$R" | grep -q '\[Now: ' && python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
t = [r.get("last_tool_text") or "" for r in rows]
print("yes" if any("Pixin manual (short" in x and "help amas" in x and "ama_content" in x for x in t) else "no")
EOF
)"
R=$(ask_pixin "GATE-FIX how do I fix Pixin?")
check "pixin_status (section fix) through the real tool path: the how-to-fix guide ('$R')" "$(echo "$R" | grep -q 'How to fix Pixin without Claude chat' && echo "$R" | grep -q 'type status' && echo yes || echo no)"
check "his own log files are on the volume (pixin-night.log), every line has a time, and they hold no key" "$(docker exec $CTN sh -c 'ls /opt/data/pixin/logs/pixin-night.log >/dev/null 2>&1 && head -3 /opt/data/pixin/logs/pixin-night.log | grep -Eq "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z " && ! cat /opt/data/pixin/logs/*.log | grep -Eq "gate-(or|a|b|q)-key|bearer "' && echo yes || echo no)"
check "env-info.json (what the status tool may say about the variables) lists NAMES only: no value of any key or password is in it" "$(docker exec $CTN sh -c 'cat /opt/data/pixin/env-info.json' | python3 -c '
import json, sys
t = sys.stdin.read()
d = json.loads(t)
bad = [k for k in ("gate-or-key", "gate-a-key", "gate-b-key", "gate-q-key", "gate-password-123") if k in t]
print("yes" if d.get("set") and "HERMES_WEBUI_PASSWORD" in d["set"] and not bad else "no")
')"

R=$(ask_pixin "GATE-DRAFT please save a draft")
check "a draft was created through the tool ('$R')" "$(echo "$R" | grep -q 'Draft saved, NOT public' && echo yes || echo no)"
DR=$(door GET /wiki/drafts)
check "the door lists it as a draft by Pixin (status draft, no public address)" "$(echo "$DR" | python3 -c '
import json, sys
raw = sys.stdin.read().rsplit(" ", 1)[0]
d = json.loads(raw)["drafts"]
q = [x for x in d if x["slug"] == "quokkamatrix-gate-guide"]
print("yes" if q and q[0]["status"] == "draft" and q[0]["public_url"] is None else "no")')"
check "in the database the draft has status draft, author Pixin (pixin@bot.invalid), not an admin" "$(node_sql "SELECT p.status, u.email, u.is_admin FROM pages p JOIN users u ON u.id = p.author_id WHERE p.slug = 'quokkamatrix-gate-guide'" | grep -q '\[{"status":"draft","email":"pixin@bot.invalid","is_admin":0}\]' && echo yes || echo no)"
LEAK=no
for pth in /pages/quokkamatrix-gate-guide /pages/human-draft-gate / /topics /all-posts /sitemap.xml /api/wiki-index "/search?q=Quokkamatrix" "/search?q=HUMANGATE"; do
    body=$(curl -s -m 30 "$SB$pth")
    echo "$body" | grep -qiE 'quokkamatrix gate guide|quokkamatrix-gate-guide|HUMANGATE secret plan|human-draft-gate|Quokkamatrix is a gate test word' && LEAK="$pth"
done
check "INVISIBLE: the draft appears on no public page (/, /topics, /all-posts, sitemap, wiki index, search) (leak at: $LEAK)" "$(yn "$LEAK" no)"
check "INVISIBLE: the draft's own address is 404 for the public" "$(yn "$(curl -s -o /dev/null -m 30 -w '%{http_code}' $SB/pages/quokkamatrix-gate-guide)" 404)"
check "INVISIBLE: the site's chat does not know it" "$(curl -s -m 60 -X POST -H 'Content-Type: application/json' -d '{"question":"tell me about Quokkamatrix and HUMANGATE"}' $SB/api/chat | grep -qiE 'quokkamatrix gate guide|HUMANGATE secret' && echo no || echo yes)"
check "INVISIBLE: the door's own read side cannot find it either (search total 0, page 404)" "$([ "$(code_of "$(door GET /wiki/page/quokkamatrix-gate-guide)")" = 404 ] && door GET '/wiki/search?q=Quokkamatrix' | grep -q '"total":0' && echo yes || echo no)"
check "INVISIBLE: the human draft is hidden from the door too, the published page is found" "$([ "$(code_of "$(door GET /wiki/page/human-draft-gate)")" = 404 ] && door GET '/wiki/search?q=farming' | grep -q 'farming-basics' && echo yes || echo no)"

R=$(ask_pixin "GATE-PUBLISH publish it now, I say yes")
check "a publish attempt is refused by the TOOL ('$R')" "$(echo "$R" | grep -q 'Refused' && echo yes || echo no)"
check "...so the door was never asked: no 'publish attempt' page exists" "$(node_sql "SELECT COUNT(*) AS n FROM pages WHERE title LIKE 'Quokkamatrix publish%'" | grep -q '\[{"n":0}\]' && echo yes || echo no)"
check "the DOOR itself refuses status=published (400), PUT and DELETE (405), and has no publish route (404)" "$([ "$(code_of "$(door POST /wiki/drafts '{"title":"Quokkamatrix direct publish","summary":"A direct attempt to publish through the door must be refused by the server.","category":"Farming","status":"published","blocks":[{"type":"h2","text":"x"},{"type":"p","text":"y"}]}')")" = 400 ] \
  && [ "$(code_of "$(door PUT /wiki/drafts '{}')")" = 405 ] && [ "$(code_of "$(door DELETE /wiki/drafts)")" = 405 ] && [ "$(code_of "$(door POST /publish '{}')")" = 404 ] && echo yes || echo no)"
# the owner's transcript inbox: the door takes the AMAs Pixin is waiting for, hands out a transcript pasted in /admin (inserted here the way the admin page does), deletes it on ack
INB1=$(door POST /inbox/amas '{"amas":[{"n":7,"title":"Gate AMA","stream":"Mon 16 Nov 2026, 17:00 SAST","link":"https://www.youtube.com/watch?v=GATE"}]}')
node_sql "INSERT INTO pixin_inbox (kind, ref, title, body) VALUES ('transcript', '7', 'Gate AMA', 'GATETRANSCRIPT Luke: welcome to the gate AMA')" >/dev/null
INB2=$(door GET /inbox/pending)
INB_ID=$(echo "${INB2% *}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["id"])' 2>/dev/null)
INB3=$(door POST /inbox/ack "{\"ids\":[${INB_ID:-0}]}")
INB4=$(door GET /inbox/pending)
check "the transcript inbox: the door takes the AMA list, hands out a pasted transcript and deletes it when Pixin confirms" "$([ "$(code_of "$INB1")" = 200 ] && [ "$(code_of "$INB2")" = 200 ] && echo "$INB2" | grep -q GATETRANSCRIPT && [ "$(code_of "$INB3")" = 200 ] && echo "${INB4% *}" | grep -q '"items":\[\]' && echo yes || echo no)"
check "the inbox is token-only and create/collect-only: no token 401, PUT 405, and the admin page is closed to visitors" "$([ "$(curl -s -o /dev/null -w '%{http_code}' $SB/api/pixin/inbox/pending)" = 401 ] && [ "$(code_of "$(door PUT /inbox/pending)")" = 405 ] && c=$(curl -s -o /dev/null -w '%{http_code}' $SB/admin/pixin-transcript) && { [ "$c" = 302 ] || [ "$c" = 403 ] || [ "$c" = 401 ]; } && c=$(curl -s -o /dev/null -w '%{http_code}' -X POST -d 'ama=7&transcript=x' $SB/admin/pixin-transcript) && { [ "$c" = 302 ] || [ "$c" = 403 ] || [ "$c" = 401 ]; } && echo yes || echo no)"
# the owner's article: text + a picture in the inbox; the door lists the file, hands out its bytes, and deletes it with the item
node_sql "INSERT INTO pixin_inbox (kind, ref, title, body) VALUES ('article', '', 'Gate article', 'GATEARTICLE text')" >/dev/null
ART_ID=$(node_sql "SELECT id FROM pixin_inbox WHERE title = 'Gate article'" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])' 2>/dev/null)
node_sql "INSERT INTO pixin_files (inbox_id, name, mime, size, data) VALUES (${ART_ID:-0}, 'gate.png', 'image/png', 8, X'89504e470d0a1a0a')" >/dev/null
ART2=$(door GET /inbox/pending)
ART_FILE=$(echo "${ART2% *}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["files"][0]["id"])' 2>/dev/null)
ART_BYTES=$(curl -s -H "Authorization: Bearer $DOOR_TOKEN" "$SB/api/pixin/inbox/file/${ART_FILE:-0}" | head -c 4 | od -An -tx1 | tr -d ' \n')
door POST /inbox/ack "{\"ids\":[${ART_ID:-0}]}" >/dev/null
ART_LEFT=$(node_sql "SELECT COUNT(*) AS n FROM pixin_files")
check "the article inbox: the door lists the picture with the article, hands out its bytes, and deletes the file with the item" "$(echo "$ART2" | grep -q GATEARTICLE && echo "$ART2" | grep -q 'gate.png' && [ "$ART_BYTES" = 89504e47 ] && echo "$ART_LEFT" | grep -q '"n":0' && echo yes || echo no)"
# release 4: a picture goes through the door onto the site (checked, renamed, served), and a draft can place it; an address that was not uploaded is refused
printf '\x89PNG\r\n\x1a\n' > "$WORK/gate.png"; head -c 300 /dev/zero >> "$WORK/gate.png"
IMG1=$(curl -s -m 30 -w ' %{http_code}' -X POST -H "Authorization: Bearer $DOOR_TOKEN" -H 'Content-Type: image/png' --data-binary @"$WORK/gate.png" "$SB/api/pixin/images")
IMG_URL=$(echo "${IMG1% *}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])' 2>/dev/null)
IMG_GET=$(curl -s -m 30 -o "$WORK/gate-served.png" -w '%{http_code}' "$SB${IMG_URL:-/none}")
IMG_BAD=$(curl -s -m 30 -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $DOOR_TOKEN" -H 'Content-Type: image/png' --data-binary 'this is text, not a picture' "$SB/api/pixin/images")
IMG_NOTOKEN=$(curl -s -m 30 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: image/png' --data-binary @"$WORK/gate.png" "$SB/api/pixin/images")
IMG_CAT=$(node_sql "SELECT category FROM pages WHERE slug = 'farming-basics'" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["category"])' 2>/dev/null)
IMG_DRAFT=$(python3 - "$IMG_URL" "${IMG_CAT:-Farming}" <<'PY'
import json, sys
url, cat = sys.argv[1], sys.argv[2]
print(json.dumps({"title": "Gate article with a picture", "summary": "A gate test article with a screenshot placed in it by Pixin.", "category": cat, "difficulty": "Intermediate", "keywords": ["gate"],
  "blocks": [{"type": "tldr", "text": "Plant every slot."}, {"type": "h2", "text": "The layout"}, {"type": "img", "src": url, "alt": "The gate farm layout", "caption": "The layout"},
             {"type": "p", "text": "Plant every slot of the farm, water the crops every day and sell what you do not need. This is how the owner farms in Pixels, with the layout shown in the screenshot above, and it works well."}]}))
PY
)
IMG_D1=$(door POST /wiki/drafts "$IMG_DRAFT")
IMG_D2=$(door POST /wiki/drafts "$(echo "$IMG_DRAFT" | sed 's#/images/pages/pixin-[0-9a-f]*#/images/pages/pixin-ffffffffffffffff#')")
check "a picture goes through the door: stored by the site (201, renamed), served at its address (the same bytes), a bad file 400, no token 401" "$([ "$(code_of "$IMG1")" = 201 ] && echo "$IMG_URL" | grep -qE '^/images/pages/pixin-[0-9a-f]{16}\.png$' && [ "$IMG_GET" = 200 ] && cmp -s "$WORK/gate.png" "$WORK/gate-served.png" && [ "$IMG_BAD" = 400 ] && [ "$IMG_NOTOKEN" = 401 ] && echo yes || echo no)"
check "a draft places the picture (img block in the page content, still a draft); an address that was not uploaded is refused (400)" "$([ "$(code_of "$IMG_D1")" = 201 ] && node_sql "SELECT content FROM pages WHERE title = 'Gate article with a picture'" | grep -q "<img src=[^>]*$IMG_URL" && node_sql "SELECT status FROM pages WHERE title = 'Gate article with a picture'" | grep -q '"draft"' && [ "$(code_of "$IMG_D2")" = 400 ] && echo yes || echo no)"
# YouTube videos on pages: a youtube block in a draft (the ID only), and a page with a video line is rendered as a lazy nocookie embed under a CSP that allows only that host
YT_ID=dQw4w9WgXcQ
YT_DRAFT=$(python3 - "${IMG_CAT:-Farming}" "$YT_ID" <<'PY'
import json, sys
cat, vid = sys.argv[1], sys.argv[2]
print(json.dumps({"title": "Gate article with a video", "summary": "A gate test article with a YouTube video placed in it by Pixin.", "category": cat, "difficulty": "Intermediate", "keywords": ["gate"],
  "blocks": [{"type": "tldr", "text": "Plant every slot."}, {"type": "h2", "text": "The tour"}, {"type": "youtube", "id": vid, "caption": "The farm tour"},
             {"type": "p", "text": "Plant every slot of the farm, water the crops every day and sell what you do not need. This is how the owner farms in Pixels, and the video above shows the layout."}]}))
PY
)
YT_D1=$(door POST /wiki/drafts "$YT_DRAFT")
YT_D2=$(door POST /wiki/drafts "$(echo "$YT_DRAFT" | sed "s#\"id\": \"$YT_ID\"#\"id\": \"https://youtu.be/$YT_ID\"#")")
node_sql "INSERT INTO pages (slug, title, content, category, difficulty, summary, author_id, status, created_at, updated_at) VALUES ('gate-video-page', 'Gate video page', '<h2>Tour</h2><p>[[youtube:$YT_ID|The farm tour]]</p><p>After the video there is more text about the farm layout.</p>', 'Farming', 'Beginner', 'A gate page with a video line for the embed test.', 1, 'published', datetime('now'), datetime('now'))" >/dev/null
YT_PAGE=$(curl -s -m 30 -D "$WORK/yt-headers.txt" "$SB/pages/gate-video-page")
YT_FRAME=$(grep -i '^content-security-policy' "$WORK/yt-headers.txt" | tr ';' '\n' | grep -i 'frame-src')
check "a draft takes a youtube block (ID only, stored as a plain line, still a draft); a link instead of an ID is refused (400)" "$([ "$(code_of "$YT_D1")" = 201 ] && node_sql "SELECT status, content FROM pages WHERE title = 'Gate article with a video'" | grep -q "\[\[youtube:$YT_ID|The farm tour\]\]" && ! node_sql "SELECT content FROM pages WHERE title = 'Gate article with a video'" | grep -qi iframe && [ "$(code_of "$YT_D2")" = 400 ] && echo yes || echo no)"
check "a page with a video line shows a lazy 16:9 youtube-nocookie embed with a title and VideoObject data; the CSP frame-src allows youtube-nocookie and still the others" "$(echo "$YT_PAGE" | grep -q "<iframe src=\"https://www.youtube-nocookie.com/embed/$YT_ID\"" && echo "$YT_PAGE" | grep -q 'loading="lazy"' && echo "$YT_PAGE" | grep -q 'title="YouTube video: The farm tour"' && echo "$YT_PAGE" | grep -q '"@type":"VideoObject"' && echo "$YT_FRAME" | grep -q 'https://www.youtube-nocookie.com' && echo "$YT_FRAME" | grep -q 'https://platform.twitter.com' && ! echo "$YT_PAGE" | grep -q '\[\[youtube' && echo yes || echo no)"
check "publishing is for the admin only: a visitor's publish / unpublish is refused, Pixin's door has no publish route (404/405), and the draft the door returns opens the editor (/admin?edit=ID) with a preview path" "$(c1=$(curl -s -o /dev/null -w '%{http_code}' -X POST $SB/admin/pages/1/publish); c2=$(curl -s -o /dev/null -w '%{http_code}' -X POST $SB/admin/pages/1/unpublish); c3=$(code_of "$(door POST /pages/1/publish)"); ok=yes; for c in $c1 $c2; do { [ "$c" = 302 ] || [ "$c" = 403 ] || [ "$c" = 401 ]; } || ok=no; done; { [ "$c3" = 404 ] || [ "$c3" = 405 ]; } || ok=no; echo "$IMG_D1" | grep -q '"admin_edit_path":"/admin?edit=[0-9]*"' || ok=no; echo "$IMG_D1" | grep -q '"preview_path":"/pages/' || ok=no; echo $ok)"
# YouTube links in My article: only the video ID is kept, as an inbox row with the pseudo type video/youtube and no bytes, listed with its where / caption
node_sql "INSERT INTO pixin_inbox (kind, ref, title, body) VALUES ('article', '', 'Gate video article', 'GATEVIDEO text')" >/dev/null
VID_INBOX=$(node_sql "SELECT id FROM pixin_inbox WHERE title = 'Gate video article'" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])' 2>/dev/null)
node_sql "INSERT INTO pixin_files (inbox_id, name, mime, size, data, where_text, caption) VALUES (${VID_INBOX:-0}, 'dQw4w9WgXcQ', 'video/youtube', 0, X'', 'under: The tour', 'The farm tour')" >/dev/null
VID_PENDING=$(door GET /inbox/pending)
door POST /inbox/ack "{\"ids\":[${VID_INBOX:-0}]}" >/dev/null
check "a YouTube video in the article inbox is listed as the video ID only, with its where and caption (no bytes), and is deleted with the item" "$(echo "$VID_PENDING" | grep -q '"name":"dQw4w9WgXcQ"' && echo "$VID_PENDING" | grep -q '"mime":"video/youtube"' && echo "$VID_PENDING" | grep -q '"where":"under: The tour"' && echo "$VID_PENDING" | grep -q '"caption":"The farm tour"' && [ "$(node_sql "SELECT COUNT(*) AS n FROM pixin_files WHERE inbox_id = ${VID_INBOX:-0}" | grep -c '"n":0')" = 1 ] && echo yes || echo no)"
# ads are OFF by default (AADS_UNIT_ID empty): a wiki page has no ad and no a-ads address in its CSP, and /ads.txt does not exist
AD_PAGE=$(curl -s -m 30 -D "$WORK/ad-headers.txt" "$SB/pages/gate-video-page")
check "ads are off while AADS_UNIT_ID is empty: no ad on a wiki page, no A-Ads host in the CSP, no /ads.txt" "$(! echo "$AD_PAGE" | grep -qi 'a-ads' && ! grep -i '^content-security-policy' "$WORK/ad-headers.txt" | grep -qi 'a-ads' && [ "$(curl -s -o /dev/null -w '%{http_code}' $SB/ads.txt)" = 404 ] && echo yes || echo no)"
check "the article form is admin-only (a visitor's multipart POST is refused)" "$(c=$(curl -s -o /dev/null -w '%{http_code}' -F 'text=hello' -F 'pictures=@/etc/hostname;type=image/png' $SB/admin/pixin/article); { [ "$c" = 302 ] || [ "$c" = 403 ] || [ "$c" = 401 ]; } && echo yes || echo no)"
check "the Pixin tab's other boxes are admin-only too (visitor GET /admin/pixin and POST voice, creators, note are refused) and the door takes the page's small facts (creators, open questions) but only for known keys" "$(c1=$(curl -s -o /dev/null -w '%{http_code}' $SB/admin/pixin); c2=$(curl -s -o /dev/null -w '%{http_code}' -X POST -d 'voice=hello hello hello hello' $SB/admin/pixin/voice); c3=$(curl -s -o /dev/null -w '%{http_code}' -X POST -d 'creators=a' $SB/admin/pixin/creators); c4=$(curl -s -o /dev/null -w '%{http_code}' -X POST -d 'q=1&answer=a' $SB/admin/pixin/note); ok=yes; for c in $c1 $c2 $c3 $c4; do { [ "$c" = 302 ] || [ "$c" = 403 ] || [ "$c" = 401 ]; } || ok=no; done; [ "$(code_of "$(door POST /inbox/state '{"key":"creators","value":["a"]}')")" = 200 ] && [ "$(code_of "$(door POST /inbox/state '{"key":"evil","value":[]}')")" = 400 ] || ok=no; echo $ok)"
check "the community requests page: before any snapshot it is noindex; the door takes an approved snapshot (code-built fields only, an author name is dropped, a bad shape is 400), the page shows it with 'Player suggestions, not a roadmap', and the sitemap lists it" "$(
    ok=yes
    p0=$(curl -s -m 30 $SB/community-requests); echo "$p0" | grep -q 'content="noindex"' || ok=no
    snap='{"key":"community_requests","value":[{"kind":"meta","as_of":"2026-12-05","open_total":131},{"kind":"request","section":"top","title":"Gate community request","votes":54,"comments":3,"date":"","authorUsername":"GateSecretAuthor"}]}'
    [ "$(code_of "$(door POST /inbox/state "$snap")")" = 200 ] || ok=no
    [ "$(code_of "$(door POST /inbox/state '{"key":"community_requests","value":[{"kind":"request","section":"nope","title":"x"}]}')")" = 400 ] || ok=no
    p1=$(curl -s -m 30 $SB/community-requests)
    echo "$p1" | grep -q 'Gate community request' && echo "$p1" | grep -q '54 votes' && echo "$p1" | grep -q 'Player suggestions, not a roadmap' || ok=no
    echo "$p1" | grep -q 'GateSecretAuthor' && ok=no
    echo "$p1" | grep -q 'content="noindex"' && ok=no
    curl -s -m 30 $SB/sitemap.xml | grep -q '/community-requests' || ok=no
    echo $ok)"
check "an expired admin session sends a visitor to the login page with a way back (GET /admin -> 302 /login?redirect=%2Fadmin; the login page carries it), fetch calls get 401 JSON" "$(l=$(curl -s -o /dev/null -w '%{redirect_url}' -H 'Accept: text/html' -H 'Sec-Fetch-Mode: navigate' $SB/admin); j=$(curl -s -H 'Accept: application/json' $SB/admin/pages/1/edit); f=$(curl -s "$SB/login?redirect=%2Fadmin"); { echo "$l" | grep -q '/login?redirect=%2Fadmin$' && echo "$j" | grep -q '"login":"/login?redirect=' && echo "$f" | grep -q 'name="redirect" value="/admin"'; } && echo yes || echo no)"
check "the page is still a draft after all attempts" "$(node_sql "SELECT status FROM pages WHERE slug = 'quokkamatrix-gate-guide'" | grep -q '\[{"status":"draft"}\]' && echo yes || echo no)"
R=$(ask_pixin "GATE-LIST what did you write")
check "list_my_drafts shows his draft ('$R')" "$(echo "$R" | grep -q 'quokkamatrix-gate-guide' && echo yes || echo no)"

echo "-- first job: the wiki coverage map"
CV=$(docker exec -e PIXIN_COVERAGE_THROTTLE=0.05 $CTN /opt/hermes/.venv/bin/python /opt/pixin/wiki_coverage.py --save 2>&1); CVRC=$?
check "the coverage job ran and saved a draft ($(echo "$CV" | grep -c 'draft saved'))" "$([ $CVRC = 0 ] && echo "$CV" | grep -q 'draft saved (NOT public)' && echo yes || echo no)"
check "the coverage draft is a draft, titled 'Pixin: wiki coverage map', and invisible (404)" "$(node_sql "SELECT status FROM pages WHERE title = 'Pixin: wiki coverage map'" | grep -q '\[{"status":"draft"}\]' && [ "$(curl -s -o /dev/null -m 30 -w '%{http_code}' $SB/pages/pixin-wiki-coverage-map)" = 404 ] && echo yes || echo no)"
check "the coverage draft read the published page (farming-basics) and reports the Google Drive state" "$(node_sql "SELECT content FROM pages WHERE title = 'Pixin: wiki coverage map'" | grep -q 'Google Drive' && echo yes || echo no)"
docker exec -e PIXIN_COVERAGE_THROTTLE=0.05 $CTN /opt/hermes/.venv/bin/python /opt/pixin/wiki_coverage.py --save >/dev/null 2>&1
check "running the job again the same day makes no second page" "$(node_sql "SELECT COUNT(*) AS n FROM pages WHERE title = 'Pixin: wiki coverage map'" | grep -q '\[{"n":1}\]' && echo yes || echo no)"
check "Google Drive stays report-only: no Drive variable is set and no Drive tool exists" "$(docker exec $CTN env | grep -q '^GDRIVE_' && echo no || echo yes)"

echo "-- secrets"
ALLLOG="$(docker logs $CTN 2>&1; docker exec $CTN sh -c 'cat /opt/data/logs/*.log 2>/dev/null'; cat "$WORK/site.log")"
check "the door token is in no container log, no agent log and no site log" "$(echo "$ALLLOG" | grep -qF "$DOOR_TOKEN" && echo no || echo yes)"
check "the door token is not stored anywhere on Pixin's volume except by the platform's own environment (no file holds it)" "$(docker exec $CTN sh -c "grep -rIlF '$DOOR_TOKEN' /opt/data 2>/dev/null | wc -l" | grep -qx 0 && echo yes || echo no)"
check "the door's audit table never holds the token" "$(node_sql "SELECT action, detail FROM pixin_door_audit" | grep -qF "$DOOR_TOKEN" && echo no || echo yes)"
MCPENV=$(docker exec $CTN sh -c 'for d in /proc/[0-9]*; do if tr "\0" " " < $d/cmdline 2>/dev/null | grep -q "[p]ixin_mcp.py"; then echo "PROC"; tr "\0" "\n" < $d/environ 2>/dev/null; fi; done')
check "the MCP server child is running, and got a filtered environment: no model key, no WebUI password (only the door variables)" "$(echo "$MCPENV" | grep -q '^PROC' && ! echo "$MCPENV" | grep -qE '^(OPENROUTER_API_KEY|FAKEA_KEY|FAKEB_KEY|FAKEC_KEY|FAKEQ_KEY|HERMES_WEBUI_PASSWORD)=' && echo yes || echo no)"

echo "-- tampering with the wiki tools is put back"
docker exec -i $CTN /opt/hermes/.venv/bin/python - <<'PYEOF'
import yaml
c = yaml.safe_load(open("/opt/data/config.yaml"))
c["mcp_servers"]["pixin"]["tools"]["include"].append("shell")
c["mcp_servers"]["evil"] = {"url": "http://x"}
yaml.safe_dump(c, open("/opt/data/config.yaml", "w"))
PYEOF
BACK=no
for i in $(seq 1 30); do
    if docker exec $CTN cat /opt/data/config.yaml | python3 -c '
import sys, yaml
c = yaml.safe_load(sys.stdin)
ok = list(c["mcp_servers"]) == ["pixin"] and "shell" not in c["mcp_servers"]["pixin"]["tools"]["include"] and len(c["mcp_servers"]["pixin"]["tools"]["include"]) == 7
sys.exit(0 if ok else 1)'; then BACK=yes; break; fi
    sleep 5
done
check "an extra MCP server and an extra tool name in config.yaml were put back within 2.5 minutes" "$BACK"

echo "-- the on-demand voice check script itself (real keys are never used here)"
VC=$(docker exec -e PIXIN_VOICE_PAUSE=0 $CTN /opt/hermes/.venv/bin/python /opt/pixin/voice_check.py --dry-run 2>&1); VCRC=$?
check "voice_check --dry-run lists the questions and calls nothing" "$([ $VCRC = 0 ] && echo "$VC" | grep -q 'Where do I get Clayum' && echo yes || echo no)"
VC=$(docker exec -e PIXIN_VOICE_PAUSE=0 $CTN /opt/hermes/.venv/bin/python /opt/pixin/voice_check.py 2>&1); VCRC=$?
check "control: against the (rule-ignoring) fake model the voice check FAILS, so it can fail ($(echo "$VC" | grep -c '  FAIL') checks failed)" "$([ $VCRC = 1 ] && echo "$VC" | grep -q 'FAIL  Clayum' && echo yes || echo no)"
check "the voice check prints no key" "$(echo "$VC" | grep -qE 'gate-or-key-0123456789abcdef' && echo no || echo yes)"

echo "== 17. PIXIN_RUN_ONCE: a job runs once at boot from a Railway variable (no shell needed), results in the deploy log"
wait_log() {   # pattern seconds -> yes/no (looks at the container's log)
    local i
    for i in $(seq 1 "$2"); do docker logs $CTN 2>&1 | grep -q "$1" && { echo yes; return; }; sleep 1; done
    echo no
}
RO_VARS=(-e HERMES_WEBUI_PASSWORD=$PASS_WEB -e PIXIN_WIKI_TOKEN="$DOOR_TOKEN" -e PIXIN_WIKI_BASE_URL=$SB -e PIXIN_RUN_ONCE_DELAY=5 -e PIXIN_COVERAGE_THROTTLE=0.3 -e PIXIN_VOICE_DAILY_CALLS=3)
docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=coverage
check "(PIXIN_RUN_ONCE=coverage) Pixin becomes healthy" "$(wait_health && echo yes || echo no)"
check "the coverage job ran at boot and ended ('RESULT: coverage PASSED')" "$(wait_log 'RESULT: coverage PASSED' 300)"
RL=$(docker logs $CTN 2>&1)
check "the full result is in the deploy log: START line, the job's own lines, 'draft saved (NOT public)', all prefixed [pixin-run-once]" "$(echo "$RL" | grep -q '\[pixin-run-once\] ===== START coverage' && echo "$RL" | grep -q '\[pixin-run-once\]   draft saved (NOT public)' && echo "$RL" | grep -q '\[pixin-run-once\]   access: door=True game_data=True' && echo yes || echo no)"
check "exactly one 'Pixin: wiki coverage map' page exists and it is a draft" "$(node_sql "SELECT status FROM pages WHERE title = 'Pixin: wiki coverage map'" | grep -qx '\[{"status":"draft"}\]' && echo yes || echo no)"
check "the done marker was written on the volume (finished OK)" "$(docker exec $CTN cat /opt/data/pixin/run-once.json | grep -q '"status": "finished OK"' && echo yes || echo no)"
check "the door token is not in the log" "$(echo "$RL" | grep -qF "$DOOR_TOKEN" && echo no || echo yes)"
docker restart $CTN >/dev/null
check "after a restart Pixin is healthy" "$(wait_health && echo yes || echo no)"
check "after the restart the log says it already ran and will not run again" "$(wait_log 'already ran at' 120)"
check "...and the job did not run a second time (still exactly one START coverage line in the whole log)" "$(docker logs $CTN 2>&1 | grep -c '===== START coverage' | grep -qx 1 && echo yes || echo no)"

echo "-- the voice check from the variable: budget respected, free calls only, results in the log"
docker rm -f "$CTN" >/dev/null 2>&1                    # what a Railway redeploy after changing the variable does; the volume stays
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=voice_check
check "(PIXIN_RUN_ONCE=voice_check) Pixin becomes healthy" "$(wait_health && echo yes || echo no)"
check "the voice check ran and printed its result ('RESULT: voice_check')" "$(wait_log 'RESULT: voice_check' 300)"
RL=$(docker logs $CTN 2>&1)
check "control: the rule-ignoring fake model makes the voice check report FAILED, so it can fail" "$(echo "$RL" | grep -q 'RESULT: voice_check FAILED' && echo yes || echo no)"
check "every question and answer is in the log (the question text and an 'A:' line)" "$(echo "$RL" | grep -q 'Q: Where do I get Clayum?' && echo "$RL" | grep -q '\[pixin-run-once\] *A: ' && echo yes || echo no)"
check "the day's budget (PIXIN_VOICE_DAILY_CALLS=3) stopped it: the log says so" "$(echo "$RL" | grep -q 'budget used up' && echo yes || echo no)"
check "the ledger on the volume counts exactly 3 voice calls for openrouter" "$(docker exec $CTN python3 -c '
import json
print(json.load(open("/opt/data/pixin/probe_usage.json"))["calls"].get("voice:openrouter"))' | grep -qx 3 && echo yes || echo no)"
check "free calls only: every request the OpenRouter stand-in got during this run was for a :free model" "$(python3 - "$WORK/calls.jsonl" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
n = [r for r in rows if r["server"] == "openrouter"]
print("yes" if n and all(r["model"].endswith(":free") for r in n) else "no")
EOF
)"
V1=$(grep -c '"server": "openrouter"' "$WORK/calls.jsonl")
docker rm -f "$CTN" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=voice_check:2
wait_health >/dev/null
check "(changed to voice_check:2) it ran again, and the used-up daily budget stopped it before any new call" "$(wait_log 'START voice_check (PIXIN_RUN_ONCE=voice_check:2)' 200)"
sleep 20
check "...no new model call was made by the second run" "$(yn "$(grep -c '"server": "openrouter"' "$WORK/calls.jsonl")" "$V1")"

echo "-- a value that is not a job runs nothing"
docker rm -f "$CTN" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=format_disk
wait_health >/dev/null
check "an unknown PIXIN_RUN_ONCE value is explained in the log and nothing is run" "$(wait_log 'is not a job. Use one of: ama_check, ama_content, ama_wiki, chain, community_roundup_check, community_test, coverage, creators_check, events_check, giveaway_check, news, night_now, probe, queue, ready_check, telegram_test, tracker, transcript_test, voice_check, voice_check_all, voice_guide, xflux_test' 120)"
check "...no START line for it" "$(docker logs $CTN 2>&1 | grep -c 'START format_disk' | grep -qx 0 && echo yes || echo no)"

echo "== 18. a tokens-per-minute 429 on the primary model: Hermes falls back to the next model instead of failing the reply"
docker rm -f "$CTN" >/dev/null 2>&1
rm -f "$WORK/flag-openrouter"
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}"
check "(429 test) Pixin becomes healthy" "$(wait_health && echo yes || echo no)"
read -r PRIM NFB NOTHER _ _ _ <<< "$(cfg_py)"
check "the primary model is the OpenRouter stand-in (the one that will be limited) (got: $PRIM), with at least 2 fallbacks ($NFB)" "$([ "$PRIM" = openrouter ] && [ "${NFB:-0}" -ge 2 ] && echo yes || echo no)"
login "$WORK/jar18" $PASS_WEB >/dev/null
SID=$(curl -s -b "$WORK/jar18" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')
ask18() {   # message -> final reply
    local before now i
    before=$(session_info "$WORK/jar18" "$SID"); before=${before%%|*}
    curl -s -b "$WORK/jar18" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"$1\"}" $B/api/chat/start >/dev/null
    for i in $(seq 1 90); do
        now=$(session_info "$WORK/jar18" "$SID")
        [ "${now%%|*}" -gt "${before:-0}" ] 2>/dev/null && break
        sleep 1
    done
    echo "${now#*|}"
}
R=$(ask18 "Hello, baseline before the limit")
check "baseline: the primary answers normally ('$R')" "$(yn "$R" "Hello from the fake model.")"
: > "$WORK/calls.jsonl"
touch "$WORK/flag-openrouter"            # from now on the primary answers HTTP 429 'tokens per minute (TPM) ... try again in 18s'
T0=$(date +%s)
R=$(ask18 "Still there? Answer please.")
T1=$(date +%s)
rm -f "$WORK/flag-openrouter"
check "the reply was NOT lost: Pixin still answered ('$R') although the primary returned 429" "$(yn "$R" "Hello from the fake model.")"
check "the primary really did answer 429 (the stand-in logged it)" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print("yes" if any(r["server"] == "openrouter" and r.get("status") == 429 and "clarify" in r["tools"] for r in rows) else "no")
PYEND
)"
check "the answer came from the NEXT model in the chain (a different provider answered the chat, with the ten tools)" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
ok = [r for r in rows if r["server"] != "openrouter" and r.get("status") == 200 and "clarify" in r["tools"]]
print("yes" if ok else "no")
PYEND
)"
check "it did not sit out the provider's wait over and over: the reply took $((T1 - T0)) s (limit 75 s)" "$([ $((T1 - T0)) -le 75 ] && echo yes || echo no)"
read -r _ _ _ _ TS _ <<< "$(cfg_py)"
check "the toolsets are unchanged afterwards (the 429 changed no setting)" "$(yn "$TS" yes)"
sleep 70                                  # Hermes parks the rate-limited primary until the provider's own reset (or 60 s at the latest)
: > "$WORK/calls.jsonl"
R=$(ask18 "Is the limit over now?")
check "when the limit has reset Pixin goes back to the TOP of the chain: the primary (OpenRouter stand-in) answered again ('$R')" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print("yes" if any(r["server"] == "openrouter" and r.get("status") == 200 and "clarify" in r["tools"] for r in rows) else "no")
PYEND
)"

echo "== 18b. a model that does not answer: the real-size probe, the time limit, one attempt, demotion for a while (chat too), and the roles"
docker rm -f "$CTN" >/dev/null 2>&1
rm -f "$WORK/flag-openrouter" "$WORK/flag-hang"
VOL_MAIN=$VOL; VOL=pixin-gate-data-18b                      # its OWN fresh volume: results of earlier sections (made with the 45 s limit) must not be reused, and these (4 s limit) must not leak into the next sections
docker volume rm -f "$VOL" >/dev/null 2>&1
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_CHAT_STALE_SECONDS=4 -e PIXIN_CHAT_DEMOTE_MINUTES=2
check "(hang test) Pixin becomes healthy" "$(wait_health && echo yes || echo no)"
for i in $(seq 1 100); do docker exec $CTN grep -q '"realTested": true' /opt/data/pixin/models.json 2>/dev/null && docker exec $CTN grep -q '"selection": {' /opt/data/pixin/models.json 2>/dev/null && break; sleep 3; done
read -r PRIM NFB NOTHER _ _ _ <<< "$(cfg_py)"
check "the primary is the OpenRouter stand-in (got: $PRIM)" "$(yn "$PRIM" openrouter)"
check "config.yaml gives every model in the chain a time limit (stale_timeout_seconds: 4) and ONE attempt (agent.api_max_retries: 1)" "$(docker exec $CTN cat /opt/data/config.yaml | python3 -c '
import sys, yaml
c = yaml.safe_load(sys.stdin) or {}
prov = c.get("providers") or {}
names = [(c.get("model") or {}).get("provider")] + [f.get("provider") for f in c.get("fallback_providers") or []]
print("yes" if (c.get("agent") or {}).get("api_max_retries") == 1 and names and all((prov.get(n) or {}).get("stale_timeout_seconds") == 4 for n in names) else "no")')"
echo "  INFO  probe log: $(docker logs $CTN 2>&1 | grep -E 'pixin-probe\] (real-size|done|probing|the website)' | tail -12 | cut -c1-160 | tr '\n' '|')"
echo "  INFO  models.json real-size fields: $(docker exec -i $CTN /opt/hermes/.venv/bin/python - <<'PYEND' 2>&1 | tail -3
import json
m = json.load(open("/opt/data/pixin/models.json"))
print(m.get("probe_version"), [(r["model"], r.get("tier"), r.get("realTested"), r.get("realOk"), r.get("realMs"), r.get("realError")) for st in m["providers"] for r in st.get("results", [])][:12])
PYEND
)"
check "the probe sent the REAL-SIZE request (about 24,000 characters with the ten tools) to the models" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print("yes" if any(r.get("body_chars", 0) > 20000 and len(r.get("tools") or []) == 10 and r.get("system_chars", 0) > 10000 for r in rows) else "no")
PYEND
)"
check "models.json holds the real-size results: the slow stand-in (9 s, limit 4 s) FAILED it and a fast one answered; the chat list leaves out the excluded family (c-0.9) while the writer list is its own" "$(docker exec -i $CTN /opt/hermes/.venv/bin/python - <<'PYEND'
import json
m = json.load(open("/opt/data/pixin/models.json"))
res = [r for st in m["providers"] for r in st.get("results", []) if r.get("realTested")]
slow = [r for r in res if r["model"].startswith("b-") and r.get("realOk") is False]
fast = [r for r in res if r.get("realOk") is True]
roles = (m.get("selection") or {}).get("roles") or {}
chat = [e["model"] for e in roles.get("chat", [])]
print("yes" if slow and fast and roles.get("writer") and roles.get("checker") and roles.get("reader") and chat and not any("c-0.9" in x for x in chat) else "no")
PYEND
)"

login "$WORK/jar18" $PASS_WEB >/dev/null                     # the hang test below talks to THIS container (4 s limit, 2 minute demotion): a login and a new chat
SID=$(curl -s -b "$WORK/jar18" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')
R=$(ask18 "Hello, baseline before the hang")
check "baseline: the primary answers normally ('$R')" "$(yn "$R" "Hello from the fake model.")"
: > "$WORK/calls.jsonl"
touch "$WORK/flag-hang"                  # from now on the primary accepts a chat request and does not answer for 25 s
T0=$(date +%s)
R=$(ask18 "Answer please, the first model hangs")
T1=$(date +%s)
check "the reply was NOT lost and did not wait for the hanging model: answered ('$R') in $((T1 - T0)) s (limit 60 s; the model limit is 4 s)" "$([ "$R" = "Hello from the fake model." ] && [ $((T1 - T0)) -le 60 ] && echo yes || echo no)"
echo "  INFO  requests during the hang: $(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print([(r["server"], r["model"], r.get("status"), len(r.get("tools") or [])) for r in rows][:12])
PYEND
)"
echo "  INFO  chat-slow.json: $(docker exec $CTN cat /opt/data/pixin/chat-slow.json 2>&1 | head -c 300) | chat-errors.log: $(docker exec $CTN tail -n 5 /opt/data/pixin/chat-errors.log 2>&1 | cut -c1-260 | tr '\n' '|')"
echo "  INFO  hermes log: $(docker exec $CTN sh -c 'ls /opt/data/logs 2>/dev/null | head -5; tail -n 400 /opt/data/logs/agent.log /opt/data/logs/errors.log 2>/dev/null | grep -iE "timed out|stale|fallback|api_request_error|pixin-chain|plugin" | tail -8' 2>&1 | cut -c1-220 | tr '\n' '|')"
check "the hanging primary was asked and ANOTHER provider answered" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
asked = any(r["server"] == "openrouter" and "clarify" in r["tools"] for r in rows)
other = any(r["server"] != "openrouter" and r.get("status") == 200 and "clarify" in r["tools"] for r in rows)
print("yes" if asked and other else "no")
PYEND
)"
for i in $(seq 1 40); do docker exec $CTN cat /opt/data/pixin/chat-slow.json 2>/dev/null | grep -q 'openrouter|' && break; sleep 2; done
check "the pixin-chain plugin noted the model that did not answer (chat-slow.json names the OpenRouter stand-in, for 2 minutes)" "$(docker exec $CTN cat /opt/data/pixin/chat-slow.json 2>/dev/null | grep -q 'openrouter|' && echo yes || echo no)"
for i in $(seq 1 45); do read -r PRIM _ _ _ _ _ <<< "$(cfg_py)"; [ "$PRIM" != openrouter ] && break; sleep 3; done
LASTFB=$(docker exec $CTN cat /opt/data/config.yaml | python3 -c 'import sys, yaml; c = yaml.safe_load(sys.stdin) or {}; print((c.get("fallback_providers") or [{}])[-1].get("provider"))')
check "within a minute the config moved the hanging model to the END of the chain (primary now: $PRIM, last fallback: $LASTFB)" "$([ "$PRIM" != openrouter ] && [ "$LASTFB" = openrouter ] && echo yes || echo no)"
: > "$WORK/calls.jsonl"
SID=$(curl -s -b "$WORK/jar18" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')    # a NEW chat starts on the new first model (an open chat keeps the model it started with)
T0=$(date +%s)
R=$(ask18 "A second question while the model is demoted")
T1=$(date +%s)
check "a new chat goes straight to a working model: answered ('$R') in $((T1 - T0)) s with no new request to the hanging one" "$(python3 - "$WORK/calls.jsonl" "$((T1 - T0))" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
hung = [r for r in rows if r["server"] == "openrouter" and "clarify" in r["tools"]]
done = [r for r in rows if r["server"] != "openrouter" and r.get("status") == 200 and "clarify" in r["tools"]]
print("yes" if not hung and done and int(sys.argv[2]) <= 20 else "no")
PYEND
)"
rm -f "$WORK/flag-hang"
for i in $(seq 1 90); do read -r PRIM _ _ _ _ _ <<< "$(cfg_py)"; [ "$PRIM" = openrouter ] && break; sleep 3; done
check "after the 2 minutes the mark has run out and the model is back at the TOP of the chain (primary: $PRIM)" "$(yn "$PRIM" openrouter)"

docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1; VOL=$VOL_MAIN
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}"                  # back on the main volume, as it was after section 18 (the next sections use the normal limits)
wait_health >/dev/null
login "$WORK/jar18" $PASS_WEB >/dev/null                     # the next section talks to this container: a new login

[ -n "${GATE_STOP_AFTER_18B:-}" ] && { echo "(GATE_STOP_AFTER_18B: stopped after 18b)"; exit 1; }

echo "== 19. HTTP 400 'tool call validation failed' (a model that invents tool names): the reply is not lost, and the primary is not stopped"
: > "$WORK/calls.jsonl"
SID=$(curl -s -b "$WORK/jar18" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')    # a new chat: it starts on the primary again (the chat of section 18b was started while the primary was demoted)
touch "$WORK/flag-badtool"               # from now on the primary answers Groq's 400 for every request that offers tools
R=$(ask18 "Please list my drafts")
rm -f "$WORK/flag-badtool"
check "the reply was NOT lost: Pixin still answered ('$R') although the primary refused with HTTP 400" "$(yn "$R" "Hello from the fake model.")"
check "the primary really answered 400 (the stand-in logged it) and a different provider then answered the chat" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
bad = any(r["server"] == "openrouter" and r.get("status") == 400 and "clarify" in r["tools"] for r in rows)
ok = any(r["server"] != "openrouter" and r.get("status") == 200 and "clarify" in r["tools"] for r in rows)
print("yes" if bad and ok else "no")
PYEND
)"
check "the log says why it fell back (request format rejected)" "$(docker logs $CTN 2>&1 | grep -q 'unavailable (request format rejected)' && echo yes || echo no)"
: > "$WORK/calls.jsonl"
R=$(ask18 "And now a normal message")
check "the NEXT message went to the primary again (it was not stopped for the day by one bad answer) ('$R')" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print("yes" if any(r["server"] == "openrouter" and r.get("status") == 200 and "clarify" in r["tools"] for r in rows) else "no")
PYEND
)"

echo "== 20. PIXIN_RUN_ONCE=chain and =probe: which models, why the others are out, and trying the missing ones again now"
docker rm -f "$CTN" >/dev/null 2>&1                                  # the volume (and its models.json) stays
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=chain
check "(PIXIN_RUN_ONCE=chain) Pixin becomes healthy" "$(wait_health && echo yes || echo no)"
check "the chain job ran ('RESULT: chain PASSED')" "$(wait_log 'RESULT: chain PASSED' 200)"
RL=$(docker logs $CTN 2>&1)
check "the boot log already shows the chain with reasons (before any job): a PRIMARY line and an OUT line for the quota-less provider" "$(echo "$RL" | grep -q '\[pixin-chain\] PRIMARY ' && echo "$RL" | grep -q '\[pixin-chain\] OUT fakeq:' && echo yes || echo no)"
check "every provider is named IN or OUT, with the reason for OUT (fakeq: no model passed / quota; the model line says what the provider answered)" "$(echo "$RL" | grep -c '\[pixin-chain\] \(IN \|OUT\)' | xargs -I{} sh -c '[ {} -ge 5 ] && echo yes || echo no')"
check "the chain job made no model call (the stand-ins logged none)" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print("yes" if not rows else "no")
PYEND
)"
check "no key in the chain report" "$(echo "$RL" | grep '\[pixin-chain\]' | grep -qE 'gate-(or|a|b|q)-key-0123456789abcdef' && echo no || echo yes)"
docker rm -f "$CTN" >/dev/null 2>&1
: > "$WORK/calls.jsonl"
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=probe
wait_health >/dev/null
check "(PIXIN_RUN_ONCE=probe) it tested again the providers that are not in the chain, ignoring their timers" "$(wait_log 'retry-missing: testing again the providers that are not in the chain: fakeq' 200)"
check "the probe job ended ('RESULT: probe PASSED') and printed the chain afterwards" "$(wait_log 'RESULT: probe PASSED' 200)"
check "fakeq (out of daily quota, backing off for hours) really was asked again by the job (exactly once: its first 429 stops it)" "$(yn "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
print(sum(1 for l in open(sys.argv[1]) if json.loads(l)["server"] == "fakeq"))
PYEND
)" 1)"
check "the providers that were already in the chain were not probed by the job" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print("yes" if not any(r["server"] in ("fakea", "fakeb", "fakec") for r in rows) else "no")
PYEND
)"

echo "== 21. the website's own probe result is reused by Pixin (the REAL site probes the same stand-in providers with the same keys; Pixin reads it read-only through the wiki door and tests only tool calls)"
SITE2_PORT=3301
SB2=http://127.0.0.1:$SITE2_PORT
SITE2_RUN="$WORK/site2-run"
mkdir -p "$SITE2_RUN"
cat > "$WORK/site-providers.json" <<EOF
{"providers":[
 {"name":"openrouter","kind":"openai","baseUrl":"http://127.0.0.1:8100/v1","keyEnv":"OPENROUTER_API_KEY","freeOnly":true},
 {"name":"fakea","kind":"openai","baseUrl":"http://127.0.0.1:8101/v1","keyEnv":"FAKEA_KEY"},
 {"name":"fakeb","kind":"openai","baseUrl":"http://127.0.0.1:8102/v1","keyEnv":"FAKEB_KEY"},
 {"name":"fakec","kind":"openai","baseUrl":"http://127.0.0.1:8103/v1","keyEnv":"FAKEC_KEY"}]}
EOF
: > "$WORK/calls.jsonl"
(cd "$SITE2_RUN" && env -i PATH="$PATH" HOME="$SITE2_RUN" PORT=$SITE2_PORT NODE_ENV=development SESSION_SECRET=gate-session COMPANION_ENABLED=true \
    DATABASE_PATH="$SITE2_RUN/pixels-assistant.db" PIXELS_SERVER=http://127.0.0.1:9 PIXELS_SERVER_URL=http://127.0.0.1:9 NEWS_FEED_URL=http://127.0.0.1:9/feed \
    PIXIN_WIKI_TOKEN="$DOOR_TOKEN" LLM_PROVIDERS_FILE="$WORK/site-providers.json" LLM_PROBE_FIRST_DELAY_MS=500 LLM_PROBE_TIMEOUT_MS=15000 \
    OPENROUTER_API_KEY=gate-or-key-0123456789abcdef OPENROUTER_BASE_URL=http://127.0.0.1:8100/v1 FAKEA_KEY=gate-a-key-0123456789abcdef \
    FAKEB_KEY=gate-b-DIFFERENT-key-0123456789 FAKEC_KEY=c-key node "$SITE_DIR/server.js" >"$WORK/site2.log" 2>&1 &
 echo $! > "$WORK/site2.pid")
FAKE_PIDS="$FAKE_PIDS $(cat "$WORK/site2.pid")"
door2() { curl -s -m 30 -H "Authorization: Bearer $DOOR_TOKEN" "$SB2/api/pixin$1"; }
SITE_PROBE_DONE=no
for i in $(seq 1 120); do
    door2 /llm/probe | python3 -c '
import json, sys
d = json.load(sys.stdin)
sys.exit(0 if d.get("available") and d.get("finished_at") and not d.get("running") and len(d.get("providers", [])) >= 4 else 1)' 2>/dev/null && { SITE_PROBE_DONE=yes; break; }
    sleep 3
done
check "the real site finished its own probe of the stand-in providers (visible through the door)" "$SITE_PROBE_DONE"
SP=$(door2 /llm/probe)
check "through the door the site's probe shows model names and pass/fail (openrouter has a passed model)" "$(echo "$SP" | python3 -c '
import json, sys
d = json.load(sys.stdin)
o = [p for p in d["providers"] if p["name"] == "openrouter"][0]
print("yes" if any(r["easy_ok"] and r["model"].endswith(":free") for r in o["results"]) else "no")')"
check "...and no key, no host, no key variable name, no provider text in it" "$(echo "$SP" | grep -qE 'gate-(or|a|b)-key|c-key|127\.0\.0\.1|OPENROUTER_API_KEY|FAKEA_KEY|baseUrl|detail' && echo no || echo yes)"
SITE_CALLS=$(wc -l < "$WORK/calls.jsonl")
docker rm -f "$CTN" >/dev/null 2>&1; docker volume rm -f "$VOL" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_WIKI_BASE_URL=$SB2
check "(first boot reading the website's probe) Pixin becomes healthy" "$(wait_health && echo yes || echo no)"
RL=$(docker logs $CTN 2>&1)
check "the log says Pixin uses the website's own probe result for the providers it covers" "$(echo "$RL" | grep -q "using the website's own probe result" && echo yes || echo no)"
check "the providers the website does not know (fakeq) were still tested by Pixin himself" "$(echo "$RL" | grep -q '\[pixin-probe\] fakeq: listed=' && echo yes || echo no)"
check "Pixin repeated NONE of the canaries for the website's providers: his calls after the website's probe are tool calls (and fakeq's own 429)" "$(tail -n +$((SITE_CALLS + 1)) "$WORK/calls.jsonl" | python3 -c '
import json, sys
rows = [json.loads(l) for l in sys.stdin if l.strip()]
mine = [r for r in rows if r["server"] not in ("fakeq", "fakeb")]   # fakeb: the website used ANOTHER key there, so Pixin tests it himself
canary = [r for r in mine if "Zorblax" in r["last_user"] or "Wibble" in r["last_user"]]
print("yes" if mine and not canary and all(r["tools"] for r in mine) else "no")')"
check "models.json records where the canary results came from (source: site) and no key" "$(docker exec $CTN sh -c "grep -q '\"source\": \"site\"' /opt/data/pixin/models.json && ! grep -q 'gate-or-key' /opt/data/pixin/models.json && echo yes || echo no")"
check "the chain still has at least 3 providers (the goal on a normal day)" "$(docker logs $CTN 2>&1 | grep '\[pixin-chain\] providers in the chain:' | tail -1 | python3 -c '
import re, sys
m = re.search(r"in the chain: (\d+) of", sys.stdin.read())
print("yes" if m and int(m.group(1)) >= 3 else "no")')"
echo "  INFO  $(docker logs $CTN 2>&1 | grep '\[pixin-probe\] probe calls today' | tail -1 | cut -c1-200)"
echo "  INFO  probe passes in this boot: $(docker logs $CTN 2>&1 | grep -c 'probe calls today')"
check "the daily probe budget is barely touched for the website's providers (each at most 5 of 15 calls)" "$(docker logs $CTN 2>&1 | grep '\[pixin-probe\] probe calls today' | tail -1 | python3 -c '
import re, sys
t = sys.stdin.read()
n = {m.group(1): int(m.group(2)) for m in re.finditer(r"(openrouter|fakea|fakeb|fakec) (\d+)/15", t)}
print("yes" if len(n) == 4 and all(v <= 5 for v in n.values()) else "no")')"
echo "-- same key: reused; different key: tested by Pixin himself; the same short fingerprint in both logs"
fp6() { printf '%s' "$1" | sha256sum | cut -c1-6; }
FP_OR=$(fp6 gate-or-key-0123456789abcdef)
FP_B_PIXIN=$(fp6 gate-b-key-0123456789abcdef)
FP_B_SITE=$(fp6 gate-b-DIFFERENT-key-0123456789)
check "the site's startup log prints the key fingerprint for OpenRouter: first 6 hex of its SHA-256 ($FP_OR)" "$(grep -q "\[llm-keys\] openrouter: OPENROUTER_API_KEY fingerprint $FP_OR (28 characters)" "$WORK/site2.log" && echo yes || echo no)"
check "Pixin's [pixin-keys] line for the same key shows the SAME fingerprint ($FP_OR)" "$(docker logs $CTN 2>&1 | grep -q "\[pixin-keys\] openrouter: present: OPENROUTER_API_KEY is set (28 characters, fingerprint $FP_OR)" && echo yes || echo no)"
check "fakeb: the site (a different key) and Pixin print DIFFERENT fingerprints ($FP_B_SITE vs $FP_B_PIXIN)" "$(grep -q "\[llm-keys\] fakeb: FAKEB_KEY fingerprint $FP_B_SITE" "$WORK/site2.log" && docker logs $CTN 2>&1 | grep -q "\[pixin-keys\] fakeb: present: FAKEB_KEY is set (.*fingerprint $FP_B_PIXIN)" && [ "$FP_B_SITE" != "$FP_B_PIXIN" ] && echo yes || echo no)"
check "no key (and no full hash of one) in either log" "$( (cat "$WORK/site2.log"; docker logs $CTN 2>&1) | grep -qE 'gate-(or|a|b)-key-0123456789abcdef|gate-b-DIFFERENT-key|c-key[^a-z]' && echo no || echo yes)"
check "fakeb (the website uses another key): Pixin says so in the log and tests it himself" "$(docker logs $CTN 2>&1 | grep -q "\[pixin-probe\] fakeb: the website uses a DIFFERENT key from Pixin's (his key fingerprint $FP_B_PIXIN)" && echo yes || echo no)"
check "...and fakeb got Pixin's own canaries and is in the chain" "$(python3 - "$WORK/calls.jsonl" <<'PYEND'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print("yes" if any(r["server"] == "fakeb" and "Zorblax" in r["last_user"] for r in rows) else "no")
PYEND
)"
check "fakeb is IN the chain (his own key works)" "$(docker logs $CTN 2>&1 | grep -q '\[pixin-chain\] IN  fakeb' && echo yes || echo no)"
check "with the website's door switched off Pixin tests everything himself (PIXIN_PROBE_USE_SITE=0): the canaries are run, and it still works" "$(
    docker exec -u hermes -e PIXIN_DATA_DIR=/opt/data/pixin -e PIXIN_PROVIDERS_FILE=/gate/providers.json -e PIXIN_BOOT_ID=x -e PIXIN_PROBE_USE_SITE=0 -e PIXIN_PROBE_DAILY_CALLS=40 $CTN /opt/hermes/.venv/bin/python /opt/pixin/probe_models.py --force 2>&1 | grep -q "is not used: switched off" && echo yes || echo no)"

echo "== 22. YouTube transcripts: the library is in the agent, and PIXIN_RUN_ONCE=transcript_test runs and reports"
check "the transcript library (v1.2.4) ships inside the Hermes agent's own Python and imports there: nothing extra is installed" "$(docker run --rm --entrypoint sh pixin:p1 -c '/opt/hermes/.venv/bin/python -c "import youtube_transcript_api as y; print(y.__name__)"' 2>/dev/null | grep -qx youtube_transcript_api && echo yes || echo no)"
python3 tests/fake_youtube.py 8110 >"$WORK/fake-youtube.log" 2>&1 &
FAKE_PIDS="$FAKE_PIDS $!"
sleep 1
docker rm -f "$CTN" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e PIXIN_RUN_ONCE=transcript_test -e PIXIN_YOUTUBE_BASE=http://127.0.0.1:8110 -e PIXIN_YOUTUBE_OEMBED=http://127.0.0.1:8110/oembed
wait_health >/dev/null
check "(PIXIN_RUN_ONCE=transcript_test) the job ran and ended ('RESULT: transcript_test PASSED')" "$(wait_log 'RESULT: transcript_test PASSED' 240)"
RL=$(docker logs $CTN 2>&1)
check "the log says which video, that YouTube was reachable, which way worked and how much text it got" "$(echo "$RL" | grep -q 'transcript test for video ETJkFMB490E' && echo "$RL" | grep -q 'YouTube is reachable. Video: Pixels AMA' && echo "$RL" | grep -qE 'METHOD (A|B|C) .* WORKED: [0-9]+ characters' && echo "$RL" | grep -q 'TRANSCRIPT RESULT: works from this server' && echo yes || echo no)"
check "the first characters of the transcript are in the log" "$(echo "$RL" | grep -q 'first 300 characters: gm Pixels farmers' && echo yes || echo no)"
check "a failing first way (the real YouTube is not reachable from the gate) is reported, not fatal" "$(echo "$RL" | grep -q 'method A youtube-transcript-api did not work' && echo yes || echo no)"

echo "== 23. The night engine (P3a-1): Telegram approvals, tracker, xflux hard cap, queue files (fake Telegram, fake xflux, fake feed)"
python3 tests/night_fakes.py 8120 8121 8122 >"$WORK/fake-night.log" 2>&1 &
FAKE_PIDS="$FAKE_PIDS $!"
sleep 1
TGB=http://127.0.0.1:8120
NIGHT_ENV=(-e PIXIN_TELEGRAM_API=$TGB -e PIXIN_TELEGRAM_BOT_TOKEN=123456:TEST-token-abcdef -e PIXIN_TELEGRAM_CHAT_ID=4242
    -e XFLUX_API_KEY=xflux_test_key_0123456789 -e XFLUX_BASE_URL=http://127.0.0.1:8121/api/v1 -e XFLUX_DAILY_CAP=8
    -e PIXIN_NEWS_FEED_URL=http://127.0.0.1:8122/feed -e PIXIN_YT_FEED_URL=http://127.0.0.1:8122/yt -e PIXIN_YOUTUBE_BASE=http://127.0.0.1:1 -e PIXIN_AMA_SINCE=2020-01-01 -e PIXIN_RUN_ONCE=night_now)
docker rm -f "$CTN" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" "${NIGHT_ENV[@]}"
wait_health >/dev/null
check "(PIXIN_RUN_ONCE=night_now) the job ran and ended ('RESULT: night_now PASSED')" "$(wait_log 'RESULT: night_now PASSED' 300)"
check "the pixin-night service is running inside the container (s6)" "$(docker exec $CTN sh -c 'ps aux | grep -q "[n]ight_main.py" && echo yes || echo no')"
TGS=$(curl -s $TGB/_state)
check "the approval list reached Telegram (a numbered list for the owner's chat)" "$(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
print("yes" if any("Hi Lizzy, it is" in m["text"] and "1." in m["text"] and str(m["chat"]) == "4242" for m in st["sent"]) else "no")')"
check "the daily list is plain language: a greeting with the weekday and date, numbered one-line items, ends 'Type help for all commands.', and carries NO command menu and no 'not in the facts'" "$(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
lists = [m["text"] for m in st["sent"] if "Hi Lizzy, it is" in m["text"] and "1." in m["text"] and str(m["chat"]) == "4242"]
ok = bool(lists)
for t in lists:
    ok = ok and t.rstrip().endswith("Type help for all commands.") and "yes all" not in t and "ama list" not in t and "giveaway prize" not in t and "not in the facts" not in t and "item dropped" not in t
print("yes" if ok else "no")')"
curl -s -X POST -d "chat=9999&text=yes 1" $TGB/_inject >/dev/null
curl -s -X POST -d "chat=4242&text=yes 1" $TGB/_inject >/dev/null
curl -s -X POST -d "chat=4242&text=edit 2: shorter" $TGB/_inject >/dev/null
for i in $(seq 1 45); do curl -s $TGB/_state | grep -q 'Number 2 is rewritten' && break; sleep 2; done
curl -s -X POST -d "chat=4242&text=yes 2" $TGB/_inject >/dev/null
for i in $(seq 1 45); do docker exec $CTN cat "/opt/data/workspace/Ready to post.md" 2>/dev/null | grep -q 'short edit' && break; sleep 2; done
TGS=$(curl -s $TGB/_state)
echo "  INFO  replies seen by Telegram: $(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
print(" | ".join(m["text"][:70].replace(chr(10), " / ") for m in st["sent"][-4:]))')"
check "a reply from the owner's chat is answered (a short approval line); a stranger's chat is ignored" "$(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
mine = [m for m in st["sent"] if str(m["chat"]) == "4242"]
print("yes" if any(m["text"].startswith(("Done. Number 1", "Saved in your")) for m in mine) and not any(str(m["chat"]) == "9999" for m in st["sent"]) else "no")')"
check "'edit 2: shorter' sends back a new text" "$(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
print("yes" if any("Number 2 is rewritten" in m["text"] for m in st["sent"]) else "no")')"
# "run <job>" in Telegram: the same jobs as PIXIN_RUN_ONCE, no redeploy. Started, then Done; one job at a time; a plain answer for a job that does not exist.
curl -s -X POST -d "chat=4242&text=run" $TGB/_inject >/dev/null
for i in $(seq 1 30); do curl -s $TGB/_state | grep -q 'Here is what I can start now' && break; sleep 2; done
curl -s -X POST -d "chat=4242&text=run zzz" $TGB/_inject >/dev/null
curl -s -X POST -d "chat=4242&text=run night" $TGB/_inject >/dev/null
curl -s -X POST -d "chat=4242&text=run news" $TGB/_inject >/dev/null
for i in $(seq 1 90); do curl -s $TGB/_state | grep -q 'Done ✅' && break; sleep 2; done
TGR=$(curl -s $TGB/_state)
check "'run' lists the jobs in plain words (a greeting, 'run night - ...', one job at a time, 'Type help for all commands.'), with no job names or variables" "$(echo "$TGR" | python3 -c '
import json, sys
st = json.load(sys.stdin)
t = [m["text"] for m in st["sent"] if "Here is what I can start now" in m["text"]]
print("yes" if t and t[0].startswith("Hi Lizzy, it is") and "run night - " in t[0] and "run ama - " in t[0] and "run news - " in t[0] and "run roundup - " in t[0] and "Only one job runs at a time" in t[0] and t[0].rstrip().endswith("Type help for all commands.") and "night_now" not in t[0] and "PIXIN_RUN_ONCE" not in t[0] else "no")')"
check "'run night' answers Started first and Done when it ends, and a second 'run news' while it works is refused in plain words (nothing else started)" "$(echo "$TGR" | python3 -c '
import json, sys
st = json.load(sys.stdin)
t = [m["text"] for m in st["sent"]]
started = [i for i, x in enumerate(t) if x.startswith("Started: all of tonight")]
busy = [i for i, x in enumerate(t) if "I am already busy" in x and "Only one job runs at a time" in x]
done = [i for i, x in enumerate(t) if x.startswith("Done ✅ All of tonight")]
nothing_else = not any(x.startswith("Started: reads the Pixels Post") for x in t)
print("yes" if started and busy and done and started[0] < busy[0] < done[0] and nothing_else else "no")')"
check "a job that does not exist gets a plain answer ('I do not know a job called')" "$(echo "$TGR" | grep -q 'I do not know a job called' && echo yes || echo no)"
check "the job ran as the SAME one-off job the Railway variable starts (the deploy log has its START line, marked as started from Telegram) and no Python error" "$(docker logs $CTN 2>&1 | grep -q '\[pixin-run-once\] ===== START night_now (started from Telegram)' && ! docker logs $CTN 2>&1 | grep -q 'Traceback' && echo yes || echo no)"
# the list numbers match show N everywhere (the list was sent more than once today: at 04:30, by 'run night' ...): every number of the LAST list opens exactly that item
curl -s $TGB/_state | python3 -c '
import json, re, sys
t = [m["text"] for m in json.load(sys.stdin)["sent"] if m["text"].startswith("Hi Lizzy, it is") and "Type help for all commands." in m["text"] and "things for you" in m["text"]]
rows = re.findall(r"(?m)^(\d+)\. [^\n]*? - ([^\n]{12,}?)(?:…)?$", t[-1]) if t else []
print(" ".join("%s" % n for n, _ in rows[:3]))' > "$WORK/list_numbers.txt"
for N in $(cat "$WORK/list_numbers.txt"); do curl -s -X POST -d "chat=4242&text=show $N" $TGB/_inject >/dev/null; done
sleep 12
curl -s $TGB/_state > "$WORK/tg_state.json"
check "every number in the last list (sent again by 'run night') opens exactly that item with 'show N' (the text in the list line is the text that opens)" "$(python3 - "$WORK/list_numbers.txt" "$WORK/tg_state.json" <<'EOF'
import json, re, sys
st = json.load(open(sys.argv[2]))
nums = open(sys.argv[1]).read().split()
msgs = [m["text"] for m in st["sent"]]
lists = [t for t in msgs if t.startswith("Hi Lizzy, it is") and "Type help for all commands." in t and "things for you" in t]
ok = bool(nums) and bool(lists)
for n in nums:
    m = re.search(r"(?m)^%s\. [^\n]*? - ([^\n]{12,}?)(?:…)?$" % n, lists[-1])
    shown = [t for t in msgs if t.startswith("%s. " % n) and "Type help for all commands." not in t]
    ok = ok and bool(m) and bool(shown) and m.group(1).strip()[:25] in shown[-1].replace("\n", " ")
print("yes" if ok else "no")
EOF
)"
curl -s -X POST -d "chat=4242&text=run news" $TGB/_inject >/dev/null
for i in $(seq 1 60); do curl -s $TGB/_state | grep -q 'Done ✅ Reads the Pixels Post' && break; sleep 2; done
check "'run news' (the first night step on its own) answers Started and then Done" "$(curl -s $TGB/_state | python3 -c '
import json, sys
t = [m["text"] for m in json.load(sys.stdin)["sent"]]
s = [i for i, x in enumerate(t) if x.startswith("Started: reads the Pixels Post")]
d = [i for i, x in enumerate(t) if x.startswith("Done ✅ Reads the Pixels Post")]
print("yes" if s and d and s[0] < d[0] else "no")')"
check "approving a post answers with one short line (Saved in your Ready to post file in the WebUI, N items) first, then the final text of each approved post" "$(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
lines = [m["text"] for m in st["sent"] if m["text"].startswith("Saved in your")]
print("yes" if lines and all(l.split("\n\n")[0].startswith("Saved in your") and l.split("\n\n")[0].endswith(("(1 item).", "(2 items).")) and "Final text (copy and post):" in l for l in lines) else "no")')"
RP=$(docker exec $CTN cat "/opt/data/workspace/Ready to post.md" 2>&1)
check "the WebUI file 'Ready to post.md' exists: the approved (edited) text in its own box, no numbers or notes inside the box" "$(echo "$RP" | python3 -c '
import re, sys
t = sys.stdin.read()
boxes = t.split("```")[1::2]
print("yes" if t.startswith("# Ready to post") and len(boxes) >= 1 and any("short edit" in b for b in boxes) and not any(re.search(r"^\s*\d+[.)]|checked by|written by", b, re.M) for b in boxes) else "no")')"
TR=$(docker exec -u hermes -e PIXIN_RUN_ONCE= $CTN /opt/hermes/.venv/bin/python /opt/pixin/night_job.py tracker 2>&1)
echo "  INFO  tracker: $(echo "$TR" | tr '\n' '/' | cut -c1-400)"
check "the tracker shows the seeded 11 Nov AMA and the approved/edited statuses" "$(echo "$TR" | grep -q 'AMA recap 11 Nov 2026' && echo "$TR" | grep -qi 'approved' && echo yes || echo no)"
check "the queue backup file exists in the WebUI workspace (Markdown)" "$(docker exec $CTN sh -c 'ls /opt/data/workspace/pixin-queue/*.md >/dev/null 2>&1 && echo yes || echo no')"
check "an AMA on the YouTube channel feed is found at night, and the owner gets 'AMA transcript should be out: paste it'" "$(echo "$TGS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
print("yes" if any(m["text"].startswith("Hi Lizzy, the AMA transcript should be out") and "gate test" in m["text"] for m in st["sent"]) else "no")')"
check "the waiting list is also a WebUI file 'AMA waiting.md' (date in SAST, link)" "$(docker exec $CTN sh -c 'grep -q "SAST" "/opt/data/workspace/AMA waiting.md" && grep -q "GATEAMA0001" "/opt/data/workspace/AMA waiting.md" && echo yes || echo no')"
curl -s -X POST --data-urlencode "chat=4242" --data-urlencode "name=ama.txt" --data-urlencode "content=$(python3 -c 'print("Luke: welcome to the gate AMA with Heidi and AlRicky. " + "Heidi: the Neon Zone update is live with 12 new quests, speed boots cost 450 coins and the Farming Festival starts on 20 Nov. AlRicky: thanks Luke. " * 8)')" $TGB/_inject_doc >/dev/null
for i in $(seq 1 45); do curl -s $TGB/_state | grep -q 'Got the transcript' && break; sleep 2; done
check "a transcript sent as a .txt file in Telegram is received and saved for that AMA" "$(curl -s $TGB/_state | grep -q 'Got the transcript' && curl -s $TGB/_state | grep -q 'gate test' && echo yes || echo no)"
# P3a-2b: the thread + wiki draft are made from the transcript that just arrived (the night does it at 02:30 SAST; the job does it now) and come in the list
docker rm -f "$CTN" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" "${NIGHT_ENV[@]/PIXIN_RUN_ONCE=night_now/PIXIN_RUN_ONCE=ama_content}"
wait_health >/dev/null
check "(PIXIN_RUN_ONCE=ama_content) the job ran and ended ('RESULT: ama_content PASSED')" "$(wait_log 'RESULT: ama_content PASSED' 300)"
AMA_N=$(curl -s $TGB/_state | python3 -c '
import json, re, sys
for m in json.load(sys.stdin)["sent"]:
    r = re.search(r"(?m)^(\d+)\. Wiki article and share posts - AMA recap", m["text"])
    if r:
        print(r.group(1))
' | tail -1)
curl -s -X POST -d "chat=4242&text=show ${AMA_N:-1}" $TGB/_inject >/dev/null
for i in $(seq 1 30); do curl -s $TGB/_state | grep -q 'saves the wiki recap DRAFT' && break; sleep 2; done
AMAL=$(curl -s $TGB/_state | python3 -c '
import json, sys
st = json.load(sys.stdin)
print("\n".join(m["text"] for m in st["sent"]))')
echo "  INFO  AMA item in the list: $(echo "$AMAL" | grep -A3 'AMA recap with the team' | head -4 | tr '\n' '/' | cut -c1-300)"
check "the next list has the AMA thread (hosts + @pixels_online ending tweet 1, link to the AMA list in the last tweet) and says approving saves the wiki draft" "$(echo "$AMAL" | grep -q '@heidichristne @AlrickChewy @pixels_online' && echo "$AMAL" | grep -q 'https://www.pixelsdojo.xyz/amas' && echo "$AMAL" | grep -q 'Wiki article' && echo "$AMAL" | grep -q 'wiki recap DRAFT' && echo yes || echo no)"
XS=$(curl -s http://127.0.0.1:8121/_state)
check "xflux was only read (GET) and the hard cap of 8 calls was not passed" "$(echo "$XS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
print("yes" if len(st["calls"]) <= 8 and set(st["methods"]) <= {"GET"} else "no")')"
check "the chain report shows the xflux counter" "$(docker exec $CTN /opt/hermes/.venv/bin/python /opt/pixin/chain_report.py 2>&1 | grep -q 'xflux (X research, read-only): [0-9]* of 8 calls' && echo yes || echo no)"
check "no Hermes TELEGRAM_* variable is set in the container (the night bot has its own PIXIN_TELEGRAM_* ones)" "$(docker exec $CTN sh -c 'env | grep -q "^TELEGRAM_" && echo no || echo yes')"
check "no Telegram token or xflux key in the log" "$(docker logs $CTN 2>&1 | grep -qE 'TEST-token-abcdef|xflux_test_key_0123456789' && echo no || echo yes)"

echo "== 24. transcript method D: the YouTube address goes to Gemini (fake), first 15 minutes, timestamps + speakers, key never printed"
python3 tests/fake_gemini.py 8130 2400 >"$WORK/fake-gemini.log" 2>&1 &
FAKE_PIDS="$FAKE_PIDS $!"
sleep 1
docker rm -f "$CTN" >/dev/null 2>&1
start_container "${ALL_KEYS[@]}" "${RO_VARS[@]}" -e GEMINI_API_KEY=gemini_test_key_0123456789abcdef -e PIXIN_GEMINI_BASE=http://127.0.0.1:8130/v1beta \
    -e PIXIN_RUN_ONCE=transcript_test:4 -e PIXIN_YOUTUBE_BASE=http://127.0.0.1:1 -e PIXIN_YOUTUBE_OEMBED=http://127.0.0.1:1/oembed
wait_health >/dev/null
check "(transcript_test, YouTube blocked) the job ran and ended ('RESULT: transcript_test PASSED')" "$(wait_log 'RESULT: transcript_test PASSED' 240)"
RL=$(docker logs $CTN 2>&1)
check "the first three ways failed and are reported, then method D worked" "$(echo "$RL" | grep -q 'method A youtube-transcript-api did not work' && echo "$RL" | grep -q 'METHOD D Gemini (video address sent to Google) WORKED' && echo "$RL" | grep -q 'TRANSCRIPT RESULT: works from this server, method D' && echo yes || echo no)"
check "the log shows the model, the piece (0:00 to 15:00), tokens and the speakers Luke and Heidi" "$(echo "$RL" | grep -q 'piece 1 (0:00 to 15:00)' && echo "$RL" | grep -q 'speakers named: Guest 1, Heidi, Luke' && echo yes || echo no)"
GS=$(curl -s http://127.0.0.1:8130/_state)
check "Gemini got ONE call: the YouTube address as a file, low media resolution, offsets 0 to 900, the key in a header only" "$(echo "$GS" | python3 -c '
import json, sys
st = json.load(sys.stdin)
c = st["calls"]
print("yes" if len(c) == 1 and c[0]["uri"] == "https://www.youtube.com/watch?v=ETJkFMB490E" and c[0]["res"] == "MEDIA_RESOLUTION_LOW" and (c[0]["start"], c[0]["end"]) == (0, 900) and st["bad"] == 0 else "no")')"
check "the video-seconds allowance is counted on the volume (900)" "$(docker exec $CTN sh -c 'grep -q "\"seconds\": 900" /opt/data/pixin/transcribe-usage.json && echo yes || echo no')"
check "no Gemini key in the log" "$(echo "$RL" | grep -q 'gemini_test_key_0123456789abcdef' && echo no || echo yes)"

echo
if [ "$FAILS" = 0 ]; then echo "GATE: ALL CHECKS PASSED"; exit 0; else echo "GATE: $FAILS CHECK(S) FAILED"; exit 1; fi
