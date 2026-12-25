# SmartSPOT image — the software vocoder

This notice is installed as `/usr/share/doc/smartspot/VOCODER-NOTICE.md` in
an image built with `SMARTSPOT_VOCODER=mbelib-neo` (the `-ambe` images). Such
an image holds one more program than the others: the vocoder plugin
`/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so`. With it,
smartspotd encodes and decodes AMBE+2 3600x2450 (DMR, Fusion DN) and AMBE
3600x2400 (D-STAR) itself, with no DV stick.

## What the plugin is built from

| Part | Where from | Revision | Licence |
|---|---|---|---|
| The adapter (`contrib/vocoder-plugins/mbelib-neo/`) | SmartSPOT, `/opt/smartspot` in the image | the image's own source | GPL-3.0-or-later (`/opt/smartspot/LICENSE`) |
| mbelib-neo | <https://github.com/arancormonk/mbelib-neo> | tag `v2.6.15`, commit `ee5c8c3434079a4d8c892751b6ac18758df09eb5` | its contributions GPL-2.0-or-later; the original mbelib code keeps its ISC notice |
| pffft-neo (its FFT) | <https://github.com/arancormonk/pffft-neo> | commit `fd97fd6368c3fbf392b27671140aee0c95d9f587` | its contributions GPL-2.0-or-later; the PFFFT and FFTPACK parts keep their own permissive terms (`LicenseRef-PFFFT`) |

The build fetched both trees from those repositories by commit and refused to
go on unless every file it compiles or includes had the digest listed in
`contrib/vocoder-plugins/mbelib-neo/*.sha256` (in `/opt/smartspot`), and
unless GitHub's archive of each commit, by its pinned SHA-256
(`image/pins.conf`: mbelib-neo `228f876d5c8e48765961968c482154710426147a05d536f215024905f8fafc07`,
pffft-neo `1bc556eba591b0d69c177e502c94eed0a9604c21fe5702d21e6c93726a6e4221`),
held exactly the files of the tree it built from. The plugin reports its
origin itself: `smartspotd -V`.

Not built into the plugin: mbelib-neo's TETRA decoder and its ETSI codebook
data (left out on purpose; the build fails if any of it is compiled), its
OP25 patch (separate developer tooling in that repository), and anything
mbelib-neo builds besides the library.

The six licence files of the two trees are next to this file, in
`vocoder-LICENSES/`, each under its path in its tree:

- `mbelib-neo/LICENSE`, `mbelib-neo/LICENSES/GPL-2.0-or-later.txt` (GNU GPL
  v2) and `mbelib-neo/LICENSES/ISC.txt` (the original mbelib's notice);
- `pffft-neo/LICENSE` (GNU GPL v2), `pffft-neo/third_party/pffft/LICENSE.txt`
  and `pffft-neo/third_party/pffft/LicenseRef-PFFFT.txt` (the notices of
  PFFFT and FFTPACK, which their terms ask to accompany the binary).

## Source code

The complete corresponding source of the plugin is the three trees above at
those revisions. They go with the image they were built into, in its
`….sources/` directory: `mbelib-neo-<commit>.tar.gz` and
`pffft-neo-<commit>.tar.gz` (GitHub's archives of the two commits, with the
digests above), the SmartSPOT source of the image, and the build recipe
(`RECIPE.txt`). The SmartSPOT source is also complete in the image, in
`/opt/smartspot`. The codec source itself is not in the image.

## Patents and what this notice does not say

mbelib-neo's own documentation (its `README.md`, "Patent Notice", and
`legal/patents.md` at the revision above) says that the use and
distribution of these vocoders may implicate patents, and that its project
has not established third-party patent clearance. The GNU GPL grants no
third-party patent rights. SmartSPOT has established no clearance either.
That a patent's projected expiration date has passed is not treated here as
clearance.

This notice is no legal opinion. It does not say that the plugin may be used
or passed on in any particular country, nor that it may not. An image offered
for download can be downloaded from anywhere. Whoever uses or hands on this
image decides for themselves whether they may do so where they are.

Every image of version 1.0.0 has the plugin. A test build without it (a
`-nocodec` image, made only when asked for, never a release) contains no
speech codec at all; its digital modes need a DV stick.
