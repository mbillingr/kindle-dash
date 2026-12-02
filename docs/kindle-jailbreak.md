# Kindle Touch Jailbreak & Dashboard — Steps Log

Device: **Kindle Touch (K5, ~2011)**, firmware **5.3.7.3** (final firmware ever released for it — no OTA risk, permanently jailbreakable).
Goal: use it as an always-on e-ink dashboard (rendered PNG refreshed via cron over Wi-Fi).
Date: December 2025–January 2026.

Sources used:

- KindleModding wiki — [K5 Jailbreak](https://kindlemodding.org/jailbreaking/Legacy/K5-Jailbreak/), [Installing KUAL & MRPI](https://kindlemodding.org/jailbreaking/Legacy/post-jailbreak/installing-kual-mrpi/)
- [KindleModding issue #194 — KT/K5 KUAL does not launch](https://github.com/KindleModding/kindlemodding.github.io/issues/194) (the DevCerts fix)
- [NiLuJe snapshots thread, MobileRead t=225030](https://www.mobileread.com/forums/showthread.php?t=225030) (KUAL + USBNetwork downloads)
- [DevCerts download, MobileRead post 4506164](https://www.mobileread.com/forums/showpost.php?p=4506164&postcount=1295)
- NiLuJe USBNetwork `README_FIRST.txt` (root account locked on FW ≥ 5.3 → key auth)

---

## 1. Jailbreak (NiLuJe K5) — ✅ worked

1. Charged the Kindle, enabled **Airplane Mode**.
2. Downloaded **`kindle-5.4-jailbreak.zip`** from the KindleModding K5 page.
3. Extracted and copied **all files** to the **root** of the Kindle's USB storage.
4. Ejected and unplugged.
5. On the Kindle: `Home → Menu → Settings → Menu → Update Your Kindle`.
6. `**** JAILBREAK ****` appeared at the bottom of the screen.
7. Rebooted manually: `Menu → Restart`.

## 2. Hotfix (MKK) — ✅ worked

1. Downloaded **`Update_hotfix_universal.bin`**, copied to the Kindle root.
2. Ejected → `Menu → Update Your Kindle` → device ran the update screens and rebooted.
3. (An "Application Error" dialog on first boot after the hotfix is expected — click Close.)

## 3. KUAL — ⚠️ failed first, fixed with KDK-2.0 + DevCerts

**What failed:** Installing KUAL via PEKI (`KUAL.sh` + `KUAL.jar` in `documents/`). Tapping KUAL in the library just refreshed the screen back — nothing launched.

**Cause (from KindleModding issue #194):** on firmware 5.3.7.3 the old firmware only trusts KDK-2.0-signed booklets, and the developer certificates must be installed on the device first.

**The fix that worked:**

1. Deleted the PEKI files (`KUAL.sh`, `KUAL.jar`) from the `documents` folder.
2. Downloaded **`KUAL-v2.7.37-gfcb45b5-20250419.tar.xz`** from the MobileRead snapshots thread; extracted it.
3. Copied **`KUAL-KDK-2.0.azw2`** into the Kindle's **`documents`** folder. (Left `extensions/` and `mrpackages/` at the root as they were.)
4. Downloaded **`DevCerts-20250419-KeyStore.zip`** (MobileRead post 4506164), copied its `.bin` files to the Kindle **root**.
5. Ejected → `Menu → Update Your Kindle` → long reboot (this installs the developer certificates).
6. After reboot: tapping **KUAL** in the library launches the launcher. ✅

## 4. USBNetwork (SSH) — ✅ worked

1. Downloaded the latest **`kindle-usbnet-*.tar.xz`** from the NiLuJe snapshots thread.
2. Copied `update_usbnet_*_install.bin` into the Kindle's **`mrpackages`** folder (over USB).
3. Ejected → KUAL → **Helper → Install MR Packages**.
4. Enabled Wi-Fi access: edited `usbnet/etc/config` on the Kindle → `USE_WIFI="true"` (kept `USE_PUBLIC_KEY="true"`).

## 5. SSH over Wi-Fi — ⚠️ password rejected, fixed with public-key auth

**What failed:** `ssh root@<kindle-ip>` over Wi-Fi — no default password works.

**Cause (from NiLuJe's USBNetwork README):** on FW ≥ 5.3 the root account is **locked**. Over USB the hack force-grants access (empty password), but over Wi-Fi sshd does real authentication. The documented solution is **public-key auth**.

**The fix that worked:**

1. On the PC: `ssh-keygen -t ed25519` (defaults, no passphrase).
2. Toggled USBNetwork **off** on the Kindle, plugged in USB so it mounted as a normal drive.
3. Appended the public key line to `usbnet/etc/authorized_keys` on the Kindle (Unix/LF line endings!).
4. Ejected, toggled USBNetwork back on (KUAL → USBNetwork).
5. `ssh -i ~/.ssh/id_ed25519 root@<kindle-ip>` → logged in. ✅
6. Ran `passwd` on the Kindle to set a working root password for future logins.

> Network troubleshooting note: on first attempts we got `no route to host` — caused by USBNetwork still being in USB-only mode and/or the Kindle dropping idle Wi-Fi. Fix: toggle USBNetwork on right before connecting, get the current IP via `;711` in the Kindle search bar, `ping` before ssh. SSH over USB works too (Kindle = RNDIS device at `192.168.15.244`, PC set to `192.168.15.201/24`) while Wi-Fi is being sorted out.

## 6. Screen drawing — ✅ verified

Over SSH, with a test image (800×600, 8-bit grayscale PNG) at the Kindle root:

```sh
eips -c                       # clear screen
eips -g /mnt/us/image.png     # draw image
```

Image displayed on the e-ink screen. ✅

## 7. Dashboard refresh loop — final setup

`/mnt/us/bin/refresh.sh` on the Kindle:

```sh
#!/bin/sh
# radio on only for the fetch, off afterwards — see power notes below
lipc-set-prop com.lab126.powerd preventScreenSaver 1
lipc-set-prop com.lab126.wifid enable 1
# (wait for association, fetch, repaint only if the PNG changed)
lipc-set-prop com.lab126.wifid enable 0
```

Canonical, full version: `kindle/refresh.sh` in the repo.

`/etc/crontab/root` on the Kindle:

```
0 * * * * /mnt/us/bin/refresh.sh
```

then touch the crontab dir to force a reload — busybox `crond` stats its
crontab directory every minute and rescans on mtime change, so edits to
`/etc/crontab/root` take effect within a minute (the K5 has no
`/etc/init.d/cron`; that path only exists on some other Kindle models).

## 8. Power notes

- E-ink draws power only during refresh; Wi-Fi radio + prevented sleep are the real consumers.
- Wi-Fi duty cycling is **implemented in `refresh.sh`** (December 2025): the radio comes on only for the fetch and goes off afterwards, and the screen is only repainted when the slide changed. The device itself stays awake the whole time because busybox `crond` cannot wake a suspended Kindle — with the radio off, an idle Touch draws very little, so this is the practical optimum for a cron-driven dashboard (measured expectation: weeks per charge instead of 1–3 days, similar to the "cordless mode" sketched below).
- Kindle stops charging at full (no overcharge), but batteries held at 100% age/swell over years — watch for screen/case bulging; a timer socket that cuts power a few hours a night reduces stress.
- Optional cordless mode: toggle Wi-Fi on/off inside the refresh script (few seconds of radio per refresh → ~1–2 weeks battery), letting the device sleep between refreshes. Needs extra tuning; not used for now.

---

## Still to do

- [x] Basic infrastructure: stdlib-only Python server on the Pi serving a rotating
  800×600 grayscale `dashboard.png` (`server/server.py`, rotation held 300 s per
  slide), plus the Kindle-side cron + wget + eips loop (`kindle/refresh.sh`).
  See the README quickstart.
- [ ] Weather slide on the server (current temp, day min/max, rain/wind/cloud,
  multi-day graph).
- [ ] Calendar slide (today's + next N events, QR code to an add-event page).
- [x] Point `refresh.sh` at the real renderer URL (same rotation endpoint today;
  will later point at the rendered weather/calendar slides).
- [ ] Optionally: make USBNetwork auto-start on boot (`config`: auto mode) so the dashboard survives power cuts without manual toggling.
