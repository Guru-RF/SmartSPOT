# Local Pi 4 + TI bench card

This card prints secrets and transmits as ON6URE on the board's default channel.
Keep it on the bench. Build from the repository root with

```sh
SMARTSPOT_TARGET=pi4-ti SMARTSPOT_VOCODER=mbelib-neo SMARTSPOT_PICO=1 SMARTSPOT_BENCH_PRINT=1 image/build.sh
```

On the first systemd boot the service waits for a connected Ethernet interface
with a usable IPv4 address and the completed SMARTSPOT-ACCESS.txt. It consumes
its enable link before sending one A4 job over that interface. The Kyocera
at ipps://172.16.31.60:443/ipp/print has a self-signed certificate. A different
public key, a timeout or an IPP error means a one-line SMARTSPOT-PRINT-ERROR.txt
on the boot partition and a spoken warning. There is no retry after submission.

The normal daemon stays installed. A temporary systemd override runs a disposable
copy with network isolation and a RAM-only configuration. The usual callsign
and audio conditions still apply. Only this copy accepts two fixed prompts on
the local radio socket, through the same announcement function as #2#. The
Python service arms the internal parrot, waits for speech to finish, gives the
operator 60 seconds, disarms, stops the radio, removes both executables and
the service, and requests poweroff. The stored callsign remains N0CALL.

The builder omits this directory from /opt/smartspot in every image and from
normal source bundles. The release flag rejects this option. To run the tests
without printing, transmitting or powering down a machine, use

```sh
python3 -B image/bench-print/test_bench.py
image/bench-print/test-radio
```
