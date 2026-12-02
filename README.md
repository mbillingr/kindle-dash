# kindle-dash

Repurposing my old Kindle Touch as an e-ink dashboard.

## Layout

- `docs/kindle-jailbreak.md` — jailbreak, SSH and `eips` setup log (done)
- `server/server.py` — stdlib-only Python HTTP server that serves a rotating dashboard image (runs on the Raspberry Pi)
- `server/kindle-dash.service` — systemd unit for the server
- `kindle/refresh.sh` — canonical Kindle-side refresh script (deploy to `/mnt/us/bin/refresh.sh`, run via cron)
- `images/` — dashboard slides: 800×600 8-bit grayscale PNGs

## Roadmap

1. Basic infrastructure — server + display loop with an image rotation (this)
2. Weather forecast slide (current/min/max, rain, wind, cloud cover, multi-day graph)
3. Calendar slide (today's events, next N events, QR code to an add-event page)

## Quickstart (server)

```sh
# on the Pi
mkdir -p /var/lib/kindle-dash/images   # drop 800x600 grayscale PNGs here
python3 server/server.py --images-dir /var/lib/kindle-dash/images
```

- `GET /dashboard.png` — current slide; advances to the next slide when the hold
  interval (default 300 s, `--hold-seconds`) has expired. The Kindle polls every
  5 minutes, so the rotation rate matches its cron.
- `GET /healthz` — "ok" when at least one image is available.
- `GET /` — status page listing the slides.

Install as a service:

```sh
sudo cp server/kindle-dash.service /etc/systemd/system/
sudo systemctl enable --now kindle-dash
```

## Quickstart (Kindle)

1. `scp -i ~/.ssh/id_ed25519 kindle/refresh.sh root@<kindle-ip>:/mnt/us/bin/refresh.sh`
2. Edit `SERVER` in the script (or set it via the deployed copy) to the Pi's address.
3. Cron entry in `/etc/crontab/root` (then `/etc/init.d/cron restart`):

```
*/5 * * * * /mnt/us/bin/refresh.sh
```

Notes: images should be 800×600 8-bit grayscale PNGs (the e-ink panel's native
format); the server serves them as-is. Keep the Kindle plugged in — see the
power notes in `docs/kindle-jailbreak.md`.
