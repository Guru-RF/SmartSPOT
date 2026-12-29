# Release images: what goes with them, and when they may go

Version **1.2.2** (`VERSION`) has five images. In [targets.conf](../targets.conf)
order they are `pi4-ti`, `pi5-ti`, `pi4-wm8960`, `pi5-wm8960` and
`zero2w-wm8960`. Each includes the vocoder plugin (`-ambe`) and
pico2wave, which speaks the announcements in English (`pico2wave -l en-US`,
Debian non-free). A build without the plugin (`-nocodec`) or
without pico2wave is a test build, made only when asked for. No release has
Piper or a voice model.
Nothing here publishes by itself. A release is published by one workflow,
started by hand (`release.yml`, below), from artifacts that passed everything
below, and only when every gate is cleared.

## From a tag to an image that may be handed out

1. **The build.** `SMARTSPOT_RELEASE=1 SMARTSPOT_TARGET=<target>
   SMARTSPOT_VOCODER=mbelib-neo image/build.sh`, on the commit of the
   tag `v1.2.2`, clean (`git status` empty), with every other setting at its
   default: anything else stops it, `SMARTSPOT_VOCODER=none` too. A release
has pico2wave without being asked (`SMARTSPOT_PICO=1` may be said, and is in
`images.yml`; `SMARTSPOT_PICO=0` stops it), and `SMARTSPOT_VOICE` stays
`none`. It writes
   `smartspot-1.2.2-<target>-ambe.img.xz` and next to it the
   manifest, the package list, `….inventory.json` (every package, its source
   package and source version, binNMUs included, and the archive it came from,
   read while the build's apt lists still existed) and `….sources/` (the
   source of what the build compiled itself, and `RECIPE.txt`). Every other
   build is a test build: `smartspot-TEST-<version>-…`, and a test build with
   the version of a release is refused.
2. **The image's own check.** `image/release/verify-built FILE`: `image/verify
   FILE --target <target> --vocoder <…> [--plugin-sha256 <the plugin's>]
   [--ti-output-max 139] [--voice pico]`, each from the image's manifest: what
   is in the image, read-only, without a network. A release image whose
   manifest says it has no plugin, or that it does not speak with pico2wave,
   is not verified at all.
3. **The bundle.** `image/release/bundle FILE` writes `….bundle/` next to the
   image: the package list read back from the image (it has to be the build's),
   every source package at exactly its version, the Go modules of its Go
   programs, the copyright file of every package, the firmware's licence, an
   SPDX SBOM, `SHA256SUMS`, and `check.txt`: `compliance.py check`, which
   fails on anything missing.
4. **Eligibility.** `image/release/eligible --for artifact|release`: fail-closed.
   A release build with the vocoder plugin and pico2wave, verified as such, with a complete bundle,
   and every gate of `gates.conf` for it cleared by a reviewed commit. Its
   target and kind come
   from the end of its name and have to be its manifest's; the output of
   `verify` has to end with the words `checks/payload.py` writes for that
   target and kind (`payload.scope`). A test build is never eligible, and is
   shown the gates it would be asked to pass.

## Where the sources come from, and how they are checked

`compliance.py sources` reads the archives the image's own apt uses
(`/etc/apt/sources.list.d` of the image) with the keyrings apt uses for them,
checks each `InRelease` with `sqv`, takes each `Sources` index by the digest
the signed file gives, and each file of a source package by the digest the
index gives. A source version the index no longer lists is taken from
snapshot.debian.org (by sha1) and checked against the signed index of the day
it came into the archive (`debian-security`, the suite itself or its
`-proposed-updates`), or for another archive, such as Raspberry Pi's, from
its pool by the `.dsc`'s digests; those that are not checked against a signed
index are listed, and the strict check fails on them. A version is never
replaced by another: what cannot be found exactly is reported missing, with
every address tried. Tailscale is no Debian source package (BSD-3-Clause, no
source obligation): its own module and the modules it was built with are
fetched from proxy.golang.org and checked against the `h1:` digests its
programs record, for their licences and source; its package brings no
copyright file, so its module's licence stands in for one, marked as such.

Two packages of Raspberry Pi OS Lite would bring no source that could go with
the image, and are not in it: Raspberry Pi Connect (`rpi-connect-lite`, purged
by `customize.sh`) and Tailscale's `tailscale-archive-keyring` (Tailscale is
installed without its Recommends; the key is the file pinned in `pins.conf`).
BlueZ is pinned (`PIN_BLUEZ_VERSION`) to a version that is in Raspberry Pi's
signed `Packages` and `Sources` indexes, because the base image's own was no
longer there. When Raspberry Pi replaces it, the build stops at it and the pin
is changed on purpose, never to whatever the archive has. Plymouth
(`PIN_PLYMOUTH_VERSION`) is pinned in the same way, to Debian's: its source, and
that of the two libraries it brings, goes into the bundle like any other.

## The gates

`gates.conf` lists what has to be decided first, and nothing but a reviewed
commit clears a gate. They start open: the source and the repository made
public, the Raspberry Pi firmware's terms, the trade mark, where the source
bundles are kept, the vocoder's distribution through GitHub (whose artifacts
and releases can be downloaded from anywhere), and for a release the hardware
decision for each image and the decision to publish.

## GitHub Actions

All three workflows use no secret but the run's own token, keep no credentials
of the checkout, and pin every action by its commit; none has a
`pull_request_target` trigger. `ci.yml` and `images.yml` have read-only rights
(`contents: read`) and publish nothing. Only the last job of `release.yml` may
write, and only the release.

- `.github/workflows/ci.yml`, on every push and pull request: the image's
  tests (`image/tests/run`, in its container without a network), `shellcheck`,
  `plan-all` (the five names and the settings `build.sh` refuses),
  `actionlint` (fetched by its digest), and the program's own tests with the
  vocoder plugin and without (`make test`, `make test-web`, `make test-update`, and
  the software update of the program itself, [`docs/UPDATE.md`](../../docs/UPDATE.md);
  the plugin from its two pinned archives, by their digests). Nothing is uploaded.
- `.github/workflows/images.yml`, only when started by hand
  (`workflow_dispatch`; `release` on the tag `v1.2.2` for a release build, and
  the runner: arm64 or x86_64 with qemu-user):
  1. **probe**: what the runner is and can do (`runner-setup --probe`) and
     `plan-all`, in the job's summary;
  2. **build**, one job for each of the five images: the build, `verify-built`,
     a step that fails unless the vocoder plugin and pico2wave are in it, the bundle and its
     volumes (`compliance.py pack`), and `eligible --for
     artifact`. The report (manifest, package list, inventory, the logs, the
     bundle's `check.txt` and JSON files) is always uploaded; the image and its
     bundle only when `eligible` says yes;
  3. **update** runs once per release on arm64 after the probe and the
     artifact gates. It builds `make update-blob` for the tagged version on
     Debian 13 with the pinned vocoder, tests the archive on a simulated unit
     and uploads it and its list of sums together as `update-<version>-arm64`.
  4. **check**, on another runner: every image that was uploaded, downloaded
     and checked again from its files alone (`check-upload`: digests, the
     bundle complete and of this manifest, `verify-built`, `eligible`).
  The artifacts of a run are kept 14 days. Making a GitHub release of them is
  not part of this workflow.
- `.github/workflows/release.yml`, only when started by hand, on the default
  branch, with the version typed out and the number of a release run of
  `images.yml`. It builds nothing:
  1. **gates**: `image/release/gates --for release`, which prints every gate
     of `gates.conf` that stands before the five images and fails while one is
     open; then the version (`VERSION`), its tag `v1.2.2` (behind the commit
     the workflow runs on) and the run (of `images.yml`, started by hand, on
     the commit of the tag, succeeded). Nothing is fetched before all of that
     holds;
  2. **check**, one job for each of the five images: the image and its bundle
     as that run uploaded them, `check-upload`, and `eligible --for release`;
  3. **publish**, the only job that may write, checks the gates once more.
     It requires the arm64 update from that same run and verifies both files
     with `tools/update_blob.py --check-release` before publishing. A missing
     archive or list of sums stops publication. It fetches the five image
     artifacts again and compares their digests with those from the checks.
     The GitHub Release includes the update pair and each image's `.img.xz`,
     `.img.xz.sha256`, manifest, package list, inventory and the volumes of
     its bundle with their `SHA256SUMS`. A release that is already there is
     left alone.

  Once every gate is cleared by reviewed commits on the default branch:

  ```
  gh workflow run images.yml --ref v1.2.2 -f release=true
  gh workflow run release.yml --ref main -f version=1.2.2 -f run_id=<that run>
  ```

  The gates before an upload (`artifact`) have to be cleared in the commit of
  the tag, because that is the `gates.conf` the release run of `images.yml`
  reads; `release.yml` checks the hardware and publication decisions on the
  default branch. No workflow writes `gates.conf`.

`runner-setup` installs what the build needs on a GitHub-hosted runner only
(it refuses anywhere else) and makes room on its disk.

## Not decided here

On 2026-12-26 the owner decided to publish all five images of 1.2.0
without a prior boot ([DECISIONS.md](DECISIONS.md)), as for 1.1.0 earlier
the same day. Board testing follows
publication. The vocoder's patent status is not settled
(`../VOCODER-NOTICE.md`), and the expiry of a patent is not taken as
clearance.
