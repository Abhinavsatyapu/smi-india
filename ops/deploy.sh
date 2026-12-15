#!/usr/bin/env bash
# Deploy dashboard + Worker to Cloudflare, make sure the D1 schema and login secrets exist, then verify the gate.
# Env: CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID, INDIA_LOGIN_PASSWORD, SMI_URL. Never prints secret values.
# Token needs Account > Workers Scripts: Edit and Account > D1: Edit (template "Edit Cloudflare Workers" + D1).
set -uo pipefail
cd "$(dirname "$0")/.."
[ -n "${CLOUDFLARE_API_TOKEN:-}" ] || { echo "::error::Add the CLOUDFLARE_API_TOKEN repo secret"; exit 1; }
[ -n "${INDIA_LOGIN_PASSWORD:-}" ] || { echo "::error::Add the INDIA_LOGIN_PASSWORD repo secret"; exit 1; }
# If the account-ID secret is not a valid 32-hex ID (e.g. a dashboard URL was pasted), let wrangler infer the
# account from the token's memberships instead of failing.
if ! printf %s "${CLOUDFLARE_ACCOUNT_ID:-}" | grep -Eq '^[0-9a-fA-F]{32}$'; then
  echo "::warning::CLOUDFLARE_ACCOUNT_ID is not a 32-character account ID - inferring the account from the API token"
  unset CLOUDFLARE_ACCOUNT_ID
fi
W="npx --yes wrangler@4"
LOG=/tmp/deploy.log; : > $LOG; : > /tmp/probe.log
API=https://api.cloudflare.com/client/v4
AUTH="Authorization: Bearer ${CLOUDFLARE_API_TOKEN}"
cfjson() { python3 -c 'import json,sys
try:
    d=json.load(sys.stdin); print(json.dumps({"success":d.get("success"),"errors":[{"code":e.get("code"),"message":e.get("message")} for e in d.get("errors") or []]}))
except Exception as e: print("unparseable", e)'; }
# resolve the account ID from the token if the secret is missing/malformed
if [ -z "${CLOUDFLARE_ACCOUNT_ID:-}" ]; then
  ACC=$(curl -s -H "$AUTH" "$API/accounts?per_page=5" | python3 -c 'import json,sys; d=json.load(sys.stdin); r=d.get("result") or []; print(r[0]["id"] if len(r)==1 else "")' 2>/dev/null || true)
  echo "accounts visible to token: $( [ -n "$ACC" ] && echo 1 || echo 'none or several')" | tee -a $LOG /tmp/probe.log
  [ -n "$ACC" ] && export CLOUDFLARE_ACCOUNT_ID=$ACC
fi
if [ -n "${CLOUDFLARE_ACCOUNT_ID:-}" ]; then
  echo "token verify: $(curl -s -H "$AUTH" "$API/user/tokens/verify" | cfjson)" | tee -a $LOG /tmp/probe.log
  echo "probe US worker settings (read): $(curl -s -H "$AUTH" "$API/accounts/$CLOUDFLARE_ACCOUNT_ID/workers/scripts/smart-money-intel/settings" | cfjson)" | tee -a $LOG /tmp/probe.log
  ST=$(curl -s -o /tmp/s.json -w '%{http_code}' -H "$AUTH" "$API/accounts/$CLOUDFLARE_ACCOUNT_ID/workers/scripts/smi-india/settings")
  echo "smi-india exists? http $ST $(cfjson < /tmp/s.json)" | tee -a $LOG /tmp/probe.log
  if [ "$ST" != 200 ]; then
    printf 'export default { async fetch() { return new Response("SMI India is deploying", { status: 503 }); } };\n' > /tmp/ph.js
    echo "create placeholder: $(curl -s -X PUT -H "$AUTH" "$API/accounts/$CLOUDFLARE_ACCOUNT_ID/workers/scripts/smi-india" \
      -F 'metadata={"main_module":"index.js","compatibility_date":"2026-12-01"};type=application/json' \
      -F 'index.js=@/tmp/ph.js;type=application/javascript+module' | cfjson)" | tee -a $LOG /tmp/probe.log
  fi
fi
rm -rf site-build && mkdir -p site-build && cp -r web/. site-build/
$W d1 execute smi-india-live --remote --file worker/schema.sql >>$LOG 2>&1 || echo "::warning::D1 schema step failed (continuing)"
ok=0
for i in 1 2 3; do
  if $W deploy 2>&1 | sed -E 's/(token|secret|key)[=: ]+[A-Za-z0-9_-]{20,}/\1=<redacted>/Ig' | tee -a $LOG; [ "${PIPESTATUS[0]}" = 0 ]; then ok=1; break; fi
  echo "deploy failed (attempt $i), retrying"; sleep $((i * 20))
done
rm -rf site-build
[ $ok = 1 ] || { echo "::error::cloudflare deploy failed"; exit 1; }
# login secrets: SESSION_KEY created once; the password hash is refreshed whenever the INDIA_LOGIN_PASSWORD secret changes
HASH=$(printf %s "$INDIA_LOGIN_PASSWORD" | sha256sum | cut -d' ' -f1)
MARK="datacache/.pw_$(printf %s "$HASH" | sha256sum | cut -c1-12)"
HAVE=$($W secret list 2>/dev/null || true)
python3 - "$HASH" "$([ -f "$MARK" ] && echo 1 || echo 0)" "$(echo "$HAVE" | grep -q 'SESSION_KEY' && echo 1 || echo 0)" > /tmp/sec.json <<'PY'
import json, secrets, sys
h, marked, have_sk = sys.argv[1], sys.argv[2] == "1", sys.argv[3] == "1"
out = {}
if not marked or not have_sk:
    out.update({"AUTH_USER": "abhinav", "AUTH_PASS_HASH": h})
if not have_sk:
    out["SESSION_KEY"] = secrets.token_hex(32)
print(json.dumps(out))
PY
if [ "$(cat /tmp/sec.json)" != "{}" ]; then
  $W secret bulk /tmp/sec.json >/dev/null && echo "login secrets updated" || echo "::error::could not set login secrets"
  mkdir -p datacache && touch "$MARK"
fi
rm -f /tmp/sec.json
URL=${SMI_URL:?}
sleep 8
H=$(curl -s --max-time 20 "$URL/__health" || true)
echo "health: $(echo "$H" | python3 -c 'import json,sys; d=json.load(sys.stdin); print({k: d.get(k) for k in ("gate","live_phase","scan")})' 2>/dev/null || echo unreadable)"
echo "$H" | grep -q '"gate":true' || { echo "::error::login gate not configured after deploy (site fails closed)"; exit 1; }
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$URL/data/scan.json")
[ "$code" = 401 ] || { echo "::error::unauthenticated /data/scan.json returned $code (expected 401)"; exit 1; }
echo "deploy ok - gate verified"
# redeploy 2026-12-15T05:18:03Z
# redeploy 2026-12-15T05:26:03Z
# redeploy 2026-12-15T05:35:15Z
