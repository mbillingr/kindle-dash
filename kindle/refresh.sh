#!/bin/sh
# kindle-dash refresh script — canonical copy, deploy to the Kindle at /mnt/us/bin/refresh.sh
# Fetches the current slide from the server and paints it on the e-ink screen.
# The dashboard updates at most hourly, so the cron entry is `0 * * * *` and
# the script power-saves between runs:
#   - Wi-Fi is only on for the few seconds of the fetch (the radio is by far
#     the biggest drain; the e-ink image persists with no power at all).
#   - The screen is only repainted when the slide actually changed, avoiding
#     pointless e-ink refreshes.
# The device itself must stay awake (preventScreenSaver): busybox crond cannot
# wake a suspended Kindle. With the radio off, an idle Kindle Touch draws very
# little, so this is the practical optimum for a cron-driven dashboard.

# busybox crond runs jobs with a minimal PATH
export PATH="/usr/bin:/bin:/sbin:/usr/sbin:$PATH"

SERVER="${DASH_SERVER:-http://192.168.0.13:8000}"
PNG=/mnt/us/dashboard.png

# keep the screen awake; cron jobs are skipped while suspended
lipc-set-prop com.lab126.powerd preventScreenSaver 1

# radio on — wifid auto-associates with the configured network
lipc-set-prop com.lab126.wifid enable 1
i=0
while [ "$i" -lt 15 ]; do
  case "$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)" in
    *CONNECT*) break ;;
  esac
  i=$((i + 1))
  sleep 1
done

# fetch with a hard timeout; on failure keep the previous slide on screen.
# The battery state is reported in the request so the server can render an
# indicator on the slide (best effort: if the powerd lipc properties are
# unavailable, the params are simply omitted and the server hides it).
BATT=$(lipc-get-prop -i com.lab126.powerd batt 2>/dev/null)
QUERY=""
case "$BATT" in
  ''|*[!0-9]*) ;;
  *) QUERY="?batt=$BATT" ;;
esac
if [ -n "$QUERY" ]; then
  case "$(lipc-get-prop -i com.lab126.powerd isCharging 2>/dev/null)" in
    1|[Yy]es|[Oo]n) QUERY="$QUERY&charging=1" ;;
    0|[Nn]o|[Oo]ff) QUERY="$QUERY&charging=0" ;;
  esac
fi

if wget -q -T 15 -O "$PNG.new" "$SERVER/dashboard.png$QUERY"; then
  if ! cmp -s "$PNG.new" "$PNG"; then
    mv "$PNG.new" "$PNG"
    eips -g "$PNG"
  else
    rm -f "$PNG.new"
  fi
else
  rm -f "$PNG.new"
fi

# radio off — the e-ink image survives this without power
lipc-set-prop com.lab126.wifid enable 0
