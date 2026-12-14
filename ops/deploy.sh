#!/usr/bin/env bash
# Deploy dashboard + Worker to Cloudflare, make sure the D1 schema and login secrets exist, then verify the gate.
# Env: CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID, INDIA_LOGIN_PASSWORD, SMI_URL. Never prints secret values.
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
rm -rf site-build && mkdir -p site-build && cp -r web/. site-build/
LOG=/tmp/deploy.log; : > $LOG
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
