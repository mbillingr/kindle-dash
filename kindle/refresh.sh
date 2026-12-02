#!/bin/sh
# kindle-dash refresh script — canonical copy, deploy to the Kindle at /mnt/us/bin/refresh.sh
# Fetches the current slide from the server and paints it on the e-ink screen.
# Set SERVER to your Raspberry Pi's address, e.g. http://192.168.1.20:8000

# busybox crond runs jobs with a minimal PATH
export PATH="/usr/bin:/bin:/sbin:/usr/sbin:$PATH"

SERVER="${DASH_SERVER:-http://192.168.0.13:8000}"

# keep the screen awake and Wi-Fi associated (cheap to re-run via cron)
lipc-set-prop com.lab126.powerd preventScreenSaver 1

wget -q "$SERVER/dashboard.png" -O /mnt/us/dashboard.png \
  && eips -g /mnt/us/dashboard.png
