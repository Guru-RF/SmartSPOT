#!/usr/bin/env bash
# SmartSPOT — first-boot self-install.
#
# Run once on the first boot of a flashed image by smartspot-firstboot.service
# (which is armed with `sudo ./bootstrap.sh prime-firstboot` when baking the
# image). It runs the full bootstrap (deps + WM8960 driver + UART + build +
# install + enable smartspotd), then reboots to apply the firmware changes.
#
# Idempotent + self-disarming: on success it writes a marker and disables the
# one-shot; on failure it leaves the one-shot armed so the next boot retries.
set -u

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
MARK="/var/lib/smartspot/.firstboot-done"
log() { printf '[firstboot] %s\n' "$*"; }

[ -e "$MARK" ] && { log "already bootstrapped — nothing to do"; exit 0; }

log "running bootstrap.sh full ..."
if ! "$SELF_DIR/bootstrap.sh" full; then
    log "bootstrap FAILED — leaving the one-shot armed to retry on next boot"
    exit 1
fi

mkdir -p "$(dirname "$MARK")"
: > "$MARK"
systemctl disable smartspot-firstboot.service 2>/dev/null || true

log "bootstrap complete — rebooting to apply WM8960 + UART firmware changes"
sleep 2
systemctl reboot
