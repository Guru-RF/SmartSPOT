# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The system update: newer versions of the operating system's packages that are on the unit already, through the system's own package tool (apt-get).
The SmartSPOT program is no package, and is not touched by it (that is update.py).

    check     apt-get fetches what its sources have now, and says what `apt-get upgrade` would do. Nothing is installed: the list is what the page shows
    apply     exactly that list, for who has seen it and said yes to it. When it would be another one by now, nothing is installed

It never begins by itself. `apt-get upgrade` brings no package that is not on the unit yet and takes none away. What cannot be updated without that stays as it is, and
the page names it: a new kernel is one of those, and a unit with the WM8960 board has a driver that was made for the kernels of its image.

A setting that somebody (or the image) has changed in a file of a package stays; the package's new version of that file is put beside it.

While packages are being put in place the unit must not go down halfway. When it is shut down or restarted meanwhile, that waits for dpkg to end, up to a quarter of
an hour (update.py: ask()). When the power goes, dpkg goes on where it was at the next system update: apply() begins with that.
"""
import contextlib
import hashlib
import re
import signal

from .update import STOPPED, job, note
from .validate import Refused, clean

APT = ("env", "DEBIAN_FRONTEND=noninteractive", "APT_LISTCHANGES_FRONTEND=none", "apt-get", "-q", "-y", "--no-remove", "-o", "DPkg::Lock::Timeout=120",
       "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold")
DPKG = ("env", "DEBIAN_FRONTEND=noninteractive", "dpkg", "--force-confdef", "--force-confold", "--configure", "-a")
FETCH = 1800                    # s for what is fetched, at most
INST, CONF = re.compile(r"Inst (\S+) (?:\[([^\]]+)\] )?\((\S+) "), re.compile(r"Conf (\S+) ")       # of `apt-get -s`: put in place, set up
KEPT = "The following packages have been kept back:"


def _run(env, what, *cmd, timeout=FETCH):
    """What a command prints. Refused, with the package tool's own first word on it, when it fails."""
    rc, out, err = env.run(list(cmd), timeout)
    if rc != 0:
        lines = [line for line in err.splitlines() if line.strip()]
        why = next((line[3:] for line in lines if line.startswith("E: ")), lines[-1] if lines else "exit status %d" % rc)
        raise Refused("%s: %s" % (what, clean(why.strip(), 240)))
    return out


def plan(env):
    """What `apt-get upgrade` would do now: ([[package, its version on the unit, the new one], ...], [packages that stay as they are],
    [packages that an earlier update has put in place and did not get to set up]). Refused when it would do anything but that."""
    lines = _run(env, "The packages could not be looked at", *APT, "-s", "upgrade").splitlines()
    new = [m.groups() for m in map(INST.match, lines) if m]
    left = {m.group(1) for m in map(CONF.match, lines) if m} - {name for name, _, _ in new}
    if any(line.startswith(("Remv ", "Purg ")) for line in lines) or any(was is None for _, was, _ in new):
        raise Refused("The package tool would add or remove packages. That is not done here.")
    kept, at = [], lines.index(KEPT) + 1 if KEPT in lines else len(lines)
    while at < len(lines) and lines[at].startswith("  "):
        kept += lines[at].split()
        at += 1
    return sorted([name, was, then] for name, was, then in new), sorted(kept), sorted(left)


def ident(items):
    """A word for exactly this list: what a yes is for."""
    return hashlib.sha256("\n".join(" ".join(x) for x in items).encode("utf-8")).hexdigest()[:16]


def _listed(env, items, kept, left, before=""):
    if not items and not left:
        return note(env, "system", state="current", kept=kept, said="The packages of this unit are up to date.")
    said = "%d package%s can be updated. Nothing has changed yet." % (len(items), "" if len(items) == 1 else "s")
    if left:
        said = "An earlier update was not finished (%s). That is done first%s" % (
            clean(" ".join(left), 200), ". " + said if items else ", and there is nothing else to update.")
    return note(env, "system", state="listed", packages=items, kept=kept, id=ident(items), said=before + said)


def check(env):
    """What would be updated. Installs nothing."""
    with job(env, "system", "checking"):
        _run(env, "The lists of packages could not be fetched", *APT, "update", "--error-on=any")
        return _listed(env, *plan(env))


@contextlib.contextmanager
def _to_its_end():
    """When the unit goes down meanwhile, dpkg ends what it does first (KillMode=mixed: only this program is told), and then this ends."""
    told = []
    was = signal.signal(signal.SIGTERM, lambda _sig, _frame: told.append(1))      # not SIG_IGN, which every program started from here would have as well
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, was)
    if told:
        raise Refused(STOPPED["system"])


def apply(env, wanted):
    """The packages of the list with that ident(), and no others."""
    with job(env, "system", "applying"):
        with _to_its_end():
            _run(env, "What an earlier update left half done could not be finished", *DPKG, timeout=None)
        items, kept, left = plan(env)
        if ident(items) == wanted:
            note(env, "system", state="applying", begun=True, packages=items, kept=kept)
            _run(env, "The packages could not be fetched", *APT, "--download-only", "upgrade")
            items, kept, left = plan(env)               # once more: the system's own timer, or somebody in a shell, can have fetched newer lists meanwhile
        if ident(items) != wanted:
            return _listed(env, items, kept, left, "The list is another one by now, and nothing was installed. ")
        with _to_its_end():
            _run(env, "The packages were not all put in place. Do the system update once more, it goes on where this one ended. The package tool says",
                 *APT, "--no-download", "upgrade", timeout=None)
        env.run([*APT, "clean"], 120)                    # what was fetched: the card is small
        return note(env, "system", state="done", packages=items, kept=kept,
                    said="%d package%s updated. Restart this unit, so that everything runs with them." % (len(items), " is" if len(items) == 1 else "s are")
                    if items else "What an earlier update left half done is finished. Restart this unit.")
