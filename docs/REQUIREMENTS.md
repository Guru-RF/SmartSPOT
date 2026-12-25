# SmartSPOT — Network / NAT requirements

What the daemon needs from the network for each backend to work, with the focus on
**NAT / port-forwarding and the (lack of) automatic port-opening (UPnP)** for the two
peer-to-peer voice protocols, **AllStar (IAX2)** and **EchoLink**. The SvxReflector
links and BrandMeister are **outbound-only client connections** and need no inbound
rules — they are not covered here. Checked against the 1.0.0 source; no router or
peer was tested for this page.

Browser access is a different matter from radio-network media: the card image's
setup pages (port 80 on the local network, optional private HTTPS inside a tailnet)
and the daemon's control port (loopback by default) are described under
[Entry points in `API.md`](API.md#entry-points). Forward neither from the internet.

> TL;DR: **Nothing in SmartSPOT opens router ports** (no UPnP/NAT-PMP client, no
> STUN/ICE/TURN, no built-in relay or EchoLink proxy). Outbound connections often
> pass an ordinary home NAT with no rules, but that is not guaranteed and was not
> tested for this page. **AllStar takes no inbound calls at all:**
> a forwarded UDP 4569 does not change that. **EchoLink can accept** an inbound
> connection when `[echolink] allow_inbound` is on (the default) and the peer's
> packets actually reach UDP 5198/5199 of the unit. Whether to make that possible
> with a forwarding rule is the owner's choice; it is not needed for outbound use.

---

## Port reference

| Backend | Protocol | Port(s) | Direction | Inbound |
|---|---|---|---|---|
| AllStar | IAX2 / UDP | **4569** UDP (`bind_port`; when it cannot be bound, an ephemeral port) | outbound calls and registration | **not supported**: a new inbound call is rejected |
| EchoLink | RTP / UDP | **5198** UDP (audio, `bind_port`) | both | with `allow_inbound = on`, if packets reach it |
| EchoLink | RTCP / UDP | **5199** UDP (control, `bind_port` + 1) | both | as above |
| EchoLink | directory / TCP | **5200** TCP (`directory_port`) | **outbound only** | — (never forward) |

These are the defaults (`src/config.c`). If you do add forwarding rules, give the
unit a **static LAN IP / DHCP reservation** so they stay valid across reboots.

---

## The UPnP situation

**There is no automatic port-opening here.** Two separate facts:

1. **The protocols don't traverse NAT by themselves.** AllStar's IAX2 and EchoLink
   are fixed-port designs with no STUN, ICE, TURN or UPnP. EchoLink's only NAT
   accommodation is the "firewall-friendly" flow: it sends from the same UDP port it
   sends to (5198→5198), so a cone NAT keeps a return mapping for a connection this
   unit started. That mapping times out without traffic, so it does not make the
   unit reachable for connections that others start.
2. **The daemon has no UPnP/NAT-PMP client.** The workers bind their fixed UDP ports
   and log a hint (`allstar: bound local UDP port 4569 (forward it for inbound)`,
   `echolink: bound UDP 5198 (audio) + 5199 (control) — forward both for inbound`).
   They ask the router for nothing. For AllStar that hint is misleading: see below.

A UPnP/NAT-PMP client (for example `miniupnpc`) is not built and not planned in
[`TODO.md`](../TODO.md).

---

## Per backend

| Backend | Outbound (this unit connects out) | Inbound (others connect to this unit) | Source |
|---|---|---|---|
| SvxReflector | client connection; usually no rules | not applicable | `src/reflector.c` |
| BrandMeister | client connection; usually no rules | not applicable | `src/bm/` |
| AllStar | registers, and calls the node that is selected (`*<slot><node>#`) | **not supported.** The worker answers a new inbound IAX2 call with REJECT, cause "no inbound calls". It answers PING/POKE, so a forwarded port can make the node look reachable to a probe, but no call is accepted | `src/allstar/allstar.c` (`as_thread`) |
| EchoLink | logs in to the directory (TCP 5200), looks up the peer, opens the QSO on UDP 5198/5199 | an idle worker that receives an SDES from a new peer accepts it when `allow_inbound = on` (the default) and sends BYE when it is off. It works only if the peer's packets reach both bound UDP ports | `src/echolink/echolink.c` (`el_thread`), `src/config.h` |
| D-STAR, YSF/Fusion | client connections to the reflector; usually no rules | not applicable | `src/dstar/`, `src/ysf/` |

### AllStar (IAX2, UDP 4569)

- **Outbound:** registration with the AllStarLink server and calls to a selected
  node are started by this unit, so an ordinary home NAT usually needs no rules for
  them (not guaranteed: strict firewalls and CGNAT can interfere).
- **Inbound:** not available in SmartSPOT: the worker rejects every new inbound
  call. A router forward of UDP 4569 does not make the daemon accept a call; it only
  lets reachability probes be answered. The log hint and the template comment that
  suggest forwarding for inbound are about reachability, not about calls.

### EchoLink (RTP/RTCP UDP 5198/5199, directory TCP 5200)

- **Directory (TCP 5200):** outbound only — the node logs in to the EchoLink
  directory and looks up peer addresses. **Never forward 5200.**
- **Connecting out** (this unit opens the QSO): usually works through a cone NAT
  with no rules, by the flow above. Not guaranteed: symmetric NAT, strict firewalls
  and CGNAT can break it.
- **Being connected to:** needs `allow_inbound = on` (the default; `off` refuses
  with BYE) **and** a path for the peer's UDP packets to 5198 and 5199 of the unit.
  On a router with a public IPv4 address that path is a forwarding rule for both
  ports, if the owner wants inbound connections at all. Leaving them unforwarded
  only means others cannot connect in.
- **No UPnP / STUN / ICE**, and no EchoLink Proxy client in the daemon.
- **Single-client rule:** do not run any other EchoLink client (a PC client or a
  second node) behind the **same public IP** — registrations collide.

---

## CGNAT

If the ISP hands out a **carrier-grade NAT** address (WAN IP in **100.64.0.0/10**,
or a **DS-Lite / IPv6-only** setup — cellular, satellite and some fibre are common
cases), **port-forwarding cannot work**: the packets never reach your router, and
EchoLink's flow trick also tends to break (CGNAT often behaves as symmetric NAT).
Then inbound EchoLink needs a relay or a tunnel to a host with a public address,
which SmartSPOT does not provide. Outbound connections may still work, but that
is not verified here.

**Before relying on inbound EchoLink:** check on the router that the WAN IPv4 address
is a genuine public address — it should match what an external "what is my IP" site
reports and **not** be in `100.64.0.0/10`. Outbound connections working does *not*
prove a public IP.
