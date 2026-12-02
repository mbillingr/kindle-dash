# kindle-dash

Repurposing my old Kindle Touch as an e-ink dashboard.

## Layout

- `docs/kindle-jailbreak.md` — jailbreak, SSH and `eips` setup log (done)
- `server/server.py` — stdlib + Pillow HTTP server that generates a weather
  forecast slide from GeoSphere Austria open data (runs on the Raspberry Pi)
- `server/weather.py` — forecast fetch (GeoSphere `nwp-v2-1h-1km`) + rendering
- `server/kindle-dash.service` — systemd unit for the server
- `kindle/refresh.sh` — canonical Kindle-side refresh script (deploy to `/mnt/us/bin/refresh.sh`, run via cron)

## Roadmap

1. Basic infrastructure — server + display loop (done)
2. Weather forecast slide (current/min/max, rain, wind, cloud cover, multi-day graph) — done
3. Calendar slide (today's events, next N events, QR code to an add-event page)
   — the weather slide already reserves the top-right 400×400 area for it

## Quickstart (server)

```sh
# on the Pi
sudo apt install python3-pil        # Pillow; fonts-dejavu-core for the labels
python3 server/server.py
```

- `GET /dashboard.png` — the weather forecast for the configured place,
  rendered live from [GeoSphere Austria's data hub](https://dataset.api.hub.geosphere.at/)
  (hourly NWP grid forecast, ~2.5 days ahead). The slide is designed as an
  800×600 landscape layout and served rotated 90° CW as a 600×800 8-bit
  grayscale PNG — the Kindle Touch's native `eips` orientation; readable when
  the device is held landscape. The Kindle reports its battery state in the
  request (`?batt=NN&charging=0|1`, see `kindle/refresh.sh`); the server
  renders a battery indicator on the slide and lists the last reading on the
  status page.
- `GET /healthz` — "ok" when a slide is available.
- `GET /` — status page: last fetch time, last error, cache TTL.

Location and tuning (env vars or flags): `DASH_PLACE`/`--place`,
`DASH_LAT`/`--lat`, `DASH_LON`/`--lon` (default: Linz Hauptbahnhof),
`DASH_CACHE_TTL`/`--cache-ttl` (default: 1800 s = 30 min, so the API is hit
at most twice an hour regardless of poll rate). On fetch failure the server
keeps serving the last good slide.

Install as a service:

```sh
sudo cp server/kindle-dash.service /etc/systemd/system/
sudo systemctl enable --now kindle-dash
```

## Quickstart (Kindle)

1. `scp -i ~/.ssh/id_ed25519 kindle/refresh.sh root@<kindle-ip>:/mnt/us/bin/refresh.sh`
2. Edit `SERVER` in the script (or set it via the deployed copy) to the Pi's address.
3. Cron entry in `/etc/crontab/root`:

```
0 * * * * /mnt/us/bin/refresh.sh
```

   The dashboard updates at most hourly, so the script only wakes Wi-Fi for
   the duration of each fetch and leaves the radio off in between — the main
   power saving (see `docs/kindle-jailbreak.md`, power notes).

No restart needed: the Kindle's busybox `crond` stats its crontab directory
(`-c /etc/crontab/`) every minute and reloads when the **directory** mtime
changes. Editing `/etc/crontab/root` in place (echo >>, sed -i) does not bump
the directory mtime — run `touch /etc/crontab` after edits so crond rescans
within a minute. (The Touch has no `/etc/init.d/cron`; if a restart is ever
required, `killall crond` and rerun `/usr/sbin/crond -c /etc/crontab/` — or
just reboot, which reloads the crontab from disk (verified working).)
Note crond cannot wake a suspended Kindle — after a reboot, run
`refresh.sh` manually once; it sets `preventScreenSaver` and the device
stays awake for cron from then on.

Notes: the slide is served as 800×600 8-bit grayscale PNG (the e-ink panel's
native format); keep the Kindle plugged in — see the
power notes in `docs/kindle-jailbreak.md`.
