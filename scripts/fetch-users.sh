#!/bin/sh
# Download the radioid.net DMR user database (callsign <-> DMR id) for the
# bridge's user_db lookup. Run periodically (e.g. weekly cron) to keep it fresh.
#
#   scripts/fetch-users.sh [output]      (default: user.csv)
set -e
OUT="${1:-user.csv}"
URL="https://radioid.net/static/user.csv"
TMP="$OUT.tmp.$$"

echo "Fetching $URL ..."
curl -fsSL "$URL" -o "$TMP"

# Sanity check: must have the expected header and a plausible size.
head -1 "$TMP" | grep -q "RADIO_ID,CALLSIGN" || { echo "unexpected format" >&2; rm -f "$TMP"; exit 1; }
lines=$(wc -l < "$TMP")
[ "$lines" -gt 1000 ] || { echo "too few rows ($lines)" >&2; rm -f "$TMP"; exit 1; }

mv "$TMP" "$OUT"
echo "Wrote $OUT ($lines rows)."
