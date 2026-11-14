#!/usr/bin/env bash
# How big is what Pixin sends to the model on EVERY call? Starts the image (default tag pixin:p1) against one fake model server,
# sends one chat, and prints the size of the system prompt (Hermes' own text + SOUL.md), the tool definitions (4 built-in + 5 wiki
# tools) and the whole request body, in characters and in estimated tokens (characters / 4, a common rule of thumb for English;
# the provider's own count is a little different). Also sizes SOUL.md and the wiki tool definitions alone.
#   scripts/measure_prompt.sh               needs Docker; no real keys
set -u
cd "$(dirname "$0")/.."
IMG=${PIXIN_IMAGE:-pixin:p1}
WORK=$(mktemp -d); CTN=pixin-measure; VOL=pixin-measure-data; B=http://127.0.0.1:8787
trap 'docker rm -f $CTN >/dev/null 2>&1; docker volume rm -f $VOL >/dev/null 2>&1; kill $FP >/dev/null 2>&1' EXIT
FAKE_NAME=openrouter FAKE_KEY=m-key-0123456789abcdef FAKE_OPENROUTER=1 FAKE_MODELS="or/model-a:free" FAKE_LOG="$WORK/calls.jsonl" python3 tests/fake_provider.py 8100 >/dev/null 2>&1 &
FP=$!
echo '{"providers":[{"name":"openrouter","kind":"openai","baseUrl":"http://127.0.0.1:8100/v1","keyEnv":"OPENROUTER_API_KEY","freeOnly":true,"agent":{"provider":"openrouter"}}]}' > "$WORK/providers.json"
sleep 1
docker run -d --name $CTN --network host -v $VOL:/opt/data -v "$WORK/providers.json":/gate/providers.json:ro -e PIXIN_PROVIDERS_FILE=/gate/providers.json \
    -e OPENROUTER_API_KEY=m-key-0123456789abcdef -e OPENROUTER_BASE_URL=http://127.0.0.1:8100/v1 -e HERMES_WEBUI_PASSWORD=measure-pass-123 \
    -e PIXIN_WIKI_TOKEN=measure-token-0123456789abcdef0123456789abcdef $IMG >/dev/null
for i in $(seq 1 60); do [ "$(curl -s -o /dev/null -w '%{http_code}' $B/health)" = 200 ] && break; sleep 3; done
curl -s -c "$WORK/jar" -o /dev/null -X POST -H 'Content-Type: application/json' -d '{"password":"measure-pass-123"}' $B/api/auth/login
SID=$(curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d '{}' $B/api/session/new | python3 -c 'import json,sys;print(json.load(sys.stdin)["session"]["session_id"])')
: > "$WORK/calls.jsonl"
curl -s -b "$WORK/jar" -X POST -H 'Content-Type: application/json' -d "{\"session_id\":\"$SID\",\"message\":\"Hi\"}" $B/api/chat/start >/dev/null
for i in $(seq 1 40); do grep -q '"tools": \[' "$WORK/calls.jsonl" 2>/dev/null && grep -q 'clarify' "$WORK/calls.jsonl" && break; sleep 1; done
python3 - "$WORK/calls.jsonl" <<'PY'
import json, os, sys
sys.path.insert(0, "pixin")
import pixin_mcp
rows = [json.loads(l) for l in open(sys.argv[1]) if "clarify" in l]
r = rows[-1]
tok = lambda n: int(round(n / 4.0))
soul = len(open("pixin/SOUL.md", encoding="utf-8").read())
wiki = len(json.dumps(pixin_mcp.tool_definitions()))
print("what Pixin sends on every model call (characters -> estimated tokens at 4 characters per token)")
print("  system prompt (Hermes text + SOUL.md): %6d -> %5d" % (r["system_chars"], tok(r["system_chars"])))
print("    of which SOUL.md:                    %6d -> %5d" % (soul, tok(soul)))
print("  tool definitions (4 built-in + 5 wiki): %5d -> %5d" % (r["tools_chars"], tok(r["tools_chars"])))
print("    of which the 5 wiki tools:           %6d -> %5d" % (wiki, tok(wiki)))
print("  whole request body:                    %6d -> %5d" % (r["body_chars"], tok(r["body_chars"])))
print("MEASURED_TOTAL_TOKENS=%d" % tok(r["body_chars"]))
PY
