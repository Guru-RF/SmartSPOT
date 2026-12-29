# Updating a unit without a new SD card

A card image with the **Update** tab can take two kinds of update while it is in
the unit:

- **Software update**: another version of the SmartSPOT program, with its web
  files and its unit file. Nothing of Raspberry Pi OS is touched.
- **System update**: newer versions of the packages of Raspberry Pi OS that are on
  the unit already. The SmartSPOT program is not touched.

Nothing starts by itself. Every step is a button, for who has signed in with the
unit's setup code. Who has not signed in sees which version runs, and that is all.

The images 1.0.0 and 1.1.0 do not have this tab: they take a newer version as a new
card. It is there from the first image that is made after them.

- [The Update tab](#the-update-tab)
- [When an update is interrupted](#when-an-update-is-interrupted)
- [Going back](#going-back)
- [In a shell](#in-a-shell)
- [What a unit accepts](#what-a-unit-accepts)
- [The two files of a software update](#the-two-files-of-a-software-update)
- [Making them](#making-them)
- [How it is put in place](#how-it-is-put-in-place)
- [Limits](#limits)

## The Update tab

**Software update**

1. **Check for an update** asks GitHub which release of SmartSPOT is the newest and
   whether it has an update for this kind of unit. Nothing is downloaded but the
   list of sums. A newer release without such a file is named as one that needs a
   new SD card.
2. **Download** fetches the update to a place where nothing runs it, and checks it.
3. **Apply** puts it in place. The hotspot goes on as it was, with the program that
   runs.
4. The tab then says **Restart required.** The new version runs after the unit has
   been restarted: Reboot is on the System page, under Power. (It runs earlier if the
   hotspot program is started again for another reason, such as a link that was saved.)

**System update**

1. **Check for system updates** has the system's own package tool (`apt-get`) fetch
   its lists, and shows each package that would change with its version now and the
   new one. Nothing is installed.
2. **Update these packages** installs exactly that list. When it would be another
   list by then, nothing is installed and the new list is shown.

Packages that would need others which are not on the unit stay as they are, and are
named below the list. A new kernel is one of those.

While one of the two goes on, the other one is refused, from the page and in a shell
alike.

## When an update is interrupted

**Software update.** The previous files are the ones that run. The new files are
written beside them and moved into place only after all of them have been checked. If
that is cut off (the power goes, the unit is restarted, the updater is killed), the
previous files are put back: at once when the updater can still do it, and else
before the hotspot program is started the next time. After that, check, download and
apply once more.

**System update.** Check and update again: it first finishes what was left half done
(`dpkg --configure -a`). When the unit is restarted or shut down from its pages while
packages are being put in place, that waits until they are, up to 15 minutes. Do not
take the power away meanwhile.

## Going back

The files from before the last software update stay on the unit. To go back to them,
open a shell on the unit (SSH is on the System page) and type:

```sh
sudo smartspot-helper update-back
```

Then restart the unit. This goes back one update, once. The same update can be
applied again afterwards.

What was there before is what comes back: every file that the update replaced, and
the files that only the update brought are taken away. Your settings are not part of
an update in either direction. If the newer version has written something into
`/etc/smartspotd/smartspotd.conf` that the older one does not know, that stays there.

There is no way back from a system update.

## In a shell

The buttons run these commands, and they do the same in a shell:

| | |
|---|---|
| `sudo smartspot-helper update-check` | is there a newer release, with an update for this unit? |
| `sudo smartspot-helper update-fetch 1.2.0` | download the update of that release and check it |
| `sudo smartspot-helper update-take FILE` | or take one that was copied to the unit, with its list of sums beside it (`FILE.sha256`) |
| `sudo smartspot-helper update-apply 1.2.0` | put it in place |
| `sudo smartspot-helper update-back` | the files from before the last update again |
| `sudo smartspot-helper system-check` | which packages would be updated; the last line has the ID of this list |
| `sudo smartspot-helper system-apply ID` | update exactly those |

## What a unit accepts

An update is refused, and the files that run stay as they are, unless all of this
holds:

- the archive has the SHA-256 on its list, and so has every file in it. The archive
  holds every file on the list and no other;
- it is newer than the program that runs and than the one that is installed. Both are
  asked which version they are. `1.2.0-test1` is older than `1.2.0`, and
  `1.2.0-5-gabcdef0` (five commits after it, as `git describe` says it) is newer. A
  version without numbers (`dev`) cannot be compared: a unit that has one, and an
  update that is one, are refused;
- every name in it stays in the install prefix `/usr/local`, and belongs to the
  SmartSPOT program there: `sbin/smartspotd`, `lib/smartspotd/`, `share/smartspotd/`
  and the unit file. An absolute path, a `..`, a link, a device or any other place is
  refused, whatever the sums say;
- it is for this kind of unit (`arm64`), in the format this unit knows;
- the new program runs on this unit, says that it is that version, and starts with
  this unit's configuration if the present one does. It is tried as the user the
  hotspot program runs as, before anything is replaced.

All of it is looked at when the update arrives, and again when it is applied.

## The two files of a software update

```
smartspot-<version>-update-<arch>.tar.xz
smartspot-<version>-update-<arch>.tar.xz.sha256
```

for example `smartspot-1.2.0-update-arm64.tar.xz`. `<version>` is the version without
the `v` of a tag. The unit looks for both, by these names, among the files of the
GitHub release `v<version>`.

**The archive** has what `make install` puts on a unit, each file under its path in
the prefix `/usr/local`:

| in the archive | on the unit | |
|---|---|---|
| `lib/smartspotd/smartspot-vocoder-mbelib-neo.so` | `/usr/local/lib/smartspotd/…` | the vocoder plugin; only when the program was built with it |
| `lib/systemd/system/smartspotd.service` | `/etc/systemd/system/smartspotd.service` | the unit file |
| `sbin/smartspotd` | `/usr/local/sbin/smartspotd` | the program, with its version in it |
| `share/smartspotd/web/*.css`, `*.html`, `*.js` | `/usr/local/share/smartspotd/web/…` | the dashboard |
| `share/smartspotd/web/app/*` | `/usr/local/share/smartspotd/web/app/…` | the remote page, scripts, stylesheet, icons and manifest |

The unit file is the one file that does not go under the prefix, because `make
install` and the image have it in `/etc`. The archive does not say so: it has the file
under the prefix, and the unit knows that one place itself. No name in an archive can
lead out of `/usr/local`.

It is a tar archive (USTAR) packed with xz. It holds plain files only, sorted by name,
without entries for directories. All belong to root (0:0), with mode 0755 for the
program and 0644 for the rest, and with one date for all (1980-01-01, or
`SOURCE_DATE_EPOCH`). The same files give the same archive, bit for bit.
`smartspotd.conf.example`, which `make install` also writes, is left out: an update
does not touch `/etc/smartspotd`.

**The list** beside it is what `sha256sum` writes, behind three lines of its own:

```
# SmartSPOT software update, format 1
# version 1.2.0
# arch arm64
<sha256>  smartspot-1.2.0-update-arm64.tar.xz
<sha256>  lib/smartspotd/smartspot-vocoder-mbelib-neo.so
<sha256>  lib/systemd/system/smartspotd.service
<sha256>  sbin/smartspotd
<sha256>  share/smartspotd/web/app.js
<sha256>  share/smartspotd/web/index.html
...
```

To look at an update by hand, in an empty directory with both files:

```sh
tar -xJf smartspot-1.2.0-update-arm64.tar.xz
sha256sum -c smartspot-1.2.0-update-arm64.tar.xz.sha256
```

The number of the format is for later: an update that this setup service could not put
in place gets another number, and is then refused with the words that it needs a new
SD card.

## Making them

```sh
make update-blob VERSION=1.2.0
```

builds the program as that version, installs it into an empty directory and packs
that. It writes the two files to `build/update/` (`UPDATE_OUT=` for another place),
reads them back the way a unit does, and prints the list. It needs Python 3.11 or
later, and what `make` needs ([VOCODER.md](VOCODER.md) for the plugin's two source
trees, or `VOCODER_BACKEND=none`).

- The version is compiled in. After a build of another version, `make clean` comes
  first; the target says so when it is needed.
- Without `VERSION=` it is what `git describe` says. A tree without a tag has no
  version that can be compared, and is refused.
- **It is for the machine and the libraries it was built for.** For the card images
  that is arm64 on the Debian release of the images (`image/pins.conf`, Debian 13): on
  a Raspberry Pi with that system, or with a cross compiler and the arm64 libraries of
  that Debian:

  ```sh
  make update-blob VERSION=1.2.0 CC=aarch64-linux-gnu-gcc \
      PKG_CONFIG="env PKG_CONFIG_LIBDIR=/usr/lib/aarch64-linux-gnu/pkgconfig pkg-config"
  ```

The make target leaves both files on disk. For a release, `images.yml` builds and
tests one arm64 update with the pinned vocoder for all five images. `release.yml`
checks both files from that run before publishing them beside the images and
source bundles. A missing file stops publication. The archive holds no licence texts and
no source. What has to go with it when it is handed out with the vocoder plugin in it
is in [VOCODER.md §5](VOCODER.md#5-licences-notices-and-patents).

The tests: `make test-update` makes an update out of this tree and puts it on a unit
that is a directory. `tests/update/run` does it all on a whole unit in a container,
from the page to the restart. The rest is in
[`image/README.md`](../image/README.md#tests) (`test_update.py`) and `make test-web`.

## How it is put in place

For who works on it ([`update.py`](../image/setup/smartspot_setup/update.py),
[`blob.py`](../image/setup/smartspot_setup/blob.py),
[`packages.py`](../image/setup/smartspot_setup/packages.py)).
`/usr/local/lib/smartspotd-update` lies beside the program, on the same file system:

1. The files go into its `new/`, each one checked on its way there, and the new
   program is tried from there.
2. The files that are in use get a second name (a hard link) in `old/`.
3. `journal.json` says which files those are. It is on the disk before anything else
   is done.
4. Each new file is renamed over the one in use, and systemd reads the unit file.
5. `journal.json` is renamed to `done.json`. From here on the update has taken place.

As long as there is a journal, it has not. Whoever finds one moves the files of
`old/` back: the updater itself when a step fails; systemd when the updater was
killed (`ExecStopPost`); and `smartspot-update-recover.service`, which is there for
that alone, before each start of the hotspot program. `update-back` turns `done.json`
into a journal again and does the same.

The work is done by `smartspot-helper`, as root, in a systemd unit of its own. The
pages have no rights for any of it: they name a step to the unit's controller, with
the version or the list that they showed. One lock covers both kinds of update.

## Limits

- **The sums say that an update arrived as it was made. They do not say who made it.**
  There is no signature. What the unit goes by is where it comes from: the releases of
  this project, over HTTPS with GitHub's certificate checked.
- The setup service itself (the setup pages, the HDMI console, the updater) is not part of
  a software update, and neither is the driver of the sound card. A version that needs
  another one of those needs a new SD card.
- A file that a newer version no longer has stays on the unit.
- Between Apply and the restart the old program runs with the new dashboard files.
- A system update leaves the kernel as it is, for the reason above.
- Tests use directories and containers. The 1.2.0 and 1.2.1 updaters also downloaded,
  checked and applied the published 1.2.2 update on simulated arm64 units.
  These tests do not cover a physical Raspberry Pi.
