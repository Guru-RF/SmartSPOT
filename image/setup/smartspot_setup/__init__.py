# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot_setup: what makes a SmartSPOT appliance image reachable and looked
after without a screen.

    fsm.py        the Ethernet-first decision: normal uplink, or the setup
                  access point with its portal (and never both)
    netctl.py     what that decision does to the system, through NetworkManager
    portal.py     the setup pages, served only on the setup access point
    provision.py  settings left on the boot partition before the first boot
    sshkeys.py    SSH public keys of the login user
    tailscale.py  joining and leaving a tailnet, at the operator's request
    cli.py        smartspot-helper: the same things from a shell, as root

Python standard library only: the image has no package of its own to install.
image/README.md is the manual; image/PROVENANCE.md says what was adapted from
TailChaser.
"""

__all__ = ["VERSION"]

VERSION = "1"
