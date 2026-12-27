#!/usr/bin/env bash
# Host tuning for a Marzban + Xray + Hysteria 2 server. Idempotent, reversible, never aborts on an unsupported knob.
#
#   marzban-tune [apply] [--profile low|medium|full|auto] [--udp on|off] [--fastopen on|off]
#                        [--mtu on|off] [--ipv6 off|keep] [--conntrack on|off] [--stability on|off] [--dry-run]
#   marzban-tune --revert        put the kernel defaults back (live) and remove what this script wrote
#   marzban-tune --show          print the current kernel values this script manages
#
# Profiles (ceilings of buffers / queues / tables; nothing here routes traffic differently):
#   low     small VPS (<= 1.5 GB RAM)      medium  typical VPS (<= 6 GB)      full  big VPS / many users
#   auto    chosen from the RAM this host has (default)
# Toggles (each independent). Turning one OFF puts the kernel back to its default *immediately* (not only after a reboot):
#   (always) classic congestion control (cubic) + fair-queueing scheduler (fq_codel) on the uplink: one heavy user cannot inflate everyone's ping
#   udp        QUIC/UDP socket buffers (Hysteria 2)
#   fastopen   TCP Fast Open
#   mtu        TCP MTU probing (paths that drop big packets)
#   ipv6       off = disable IPv6 (this project is IPv4 only) | keep
#   conntrack  connection-tracking table sized for many users + shorter idle timeouts (full table = dropped packets = "no ping")
#   stability  faster TIME_WAIT reuse, dead-peer detection (keepalive), SYN-flood protection, bigger NIC poll budget, low swappiness
# Environment: SYSCTL_FILE (default /etc/sysctl.d/99-marzban.conf), APP_DIR, DATA_DIR
set -uo pipefail
FILE="${SYSCTL_FILE:-/etc/sysctl.d/99-marzban.conf}"
MODPROBE_FILE="${MODPROBE_FILE:-/etc/modprobe.d/marzban-conntrack.conf}"
APP_DIR="${APP_DIR:-/opt/marzban}"; DATA_DIR="${DATA_DIR:-/var/lib/marzban}"
CONF="$APP_DIR/tune.conf"; STATE="$DATA_DIR/update/tune.json"
PROFILE=""; UDP=""; FASTOPEN=""; MTU=""; IPV6=""; CONNTRACK=""; STABILITY=""; MODE=apply
PROFILE_SAVED=""; UDP_SAVED=""; FASTOPEN_SAVED=""; MTU_SAVED=""; IPV6_SAVED=""; CONNTRACK_SAVED=""; STABILITY_SAVED=""

if [ -f "$CONF" ]; then   # remembered choices (key=value, parsed not sourced)
    while IFS='=' read -r k v; do
        case "$k" in PROFILE|UDP|FASTOPEN|MTU|IPV6|CONNTRACK|STABILITY) printf -v "${k}_SAVED" '%s' "$v" ;; esac
    done <"$CONF"
fi
onoff() { case "$1" in on|off) ;; *) echo "expected on|off, got '$1'" >&2; exit 2 ;; esac; }
while [ $# -gt 0 ]; do case "$1" in
    apply) MODE=apply ;; --dry-run) MODE=dry ;; --revert) MODE=revert ;; --show) MODE=show ;;
    --profile) case "${2:-}" in low|medium|full|auto) PROFILE="$2" ;; *) echo "profile: low|medium|full|auto" >&2; exit 2 ;; esac; shift ;;
    --udp) onoff "${2:-}"; UDP="$2"; shift ;;
    --fastopen) onoff "${2:-}"; FASTOPEN="$2"; shift ;; --mtu) onoff "${2:-}"; MTU="$2"; shift ;;
    --conntrack) onoff "${2:-}"; CONNTRACK="$2"; shift ;; --stability) onoff "${2:-}"; STABILITY="$2"; shift ;;
    --ipv6) case "${2:-}" in off|keep) IPV6="$2" ;; *) echo "ipv6: off|keep" >&2; exit 2 ;; esac; shift ;;
    --keep-ipv6) IPV6=keep ;;
    -h|--help) sed -n 2,22p "$0"; exit 0 ;; *) echo "unknown option: $1" >&2; exit 2 ;; esac; shift; done
PROFILE="${PROFILE:-${PROFILE_SAVED:-auto}}"; UDP="${UDP:-${UDP_SAVED:-on}}"
FASTOPEN="${FASTOPEN:-${FASTOPEN_SAVED:-off}}"; MTU="${MTU:-${MTU_SAVED:-on}}"; IPV6="${IPV6:-${IPV6_SAVED:-off}}"
CONNTRACK="${CONNTRACK:-${CONNTRACK_SAVED:-on}}"; STABILITY="${STABILITY:-${STABILITY_SAVED:-on}}"

has() { [ -e "/proc/sys/$(echo "$1" | tr . /)" ]; }
cur() { cat "/proc/sys/$(echo "$1" | tr . /)" 2>/dev/null | tr '\t' ' '; }

KEYS="net.ipv4.tcp_congestion_control net.core.default_qdisc net.core.rmem_max net.core.wmem_max net.ipv4.udp_rmem_min net.ipv4.udp_wmem_min net.core.somaxconn net.core.netdev_max_backlog net.core.netdev_budget net.ipv4.tcp_fastopen net.ipv4.tcp_mtu_probing net.ipv4.tcp_notsent_lowat net.ipv6.conf.all.disable_ipv6 fs.file-max net.netfilter.nf_conntrack_max net.netfilter.nf_conntrack_count net.ipv4.tcp_tw_reuse net.ipv4.tcp_fin_timeout net.ipv4.tcp_keepalive_time net.ipv4.tcp_syncookies vm.swappiness"
if [ "$MODE" = show ]; then for k in $KEYS; do has "$k" && echo "$k = $(cur "$k")"; done; exit 0; fi

lines=()      # what the sysctl file will contain (and what is applied live)
add() { has "$1" && lines+=("$1 = $2") || echo "skip $1 (not available on this kernel/container)" >&2; }
addmax() {    # raise-only: never lower a value the host already has
    local c; c="$(cur "$1")"; c="${c%% *}"
    if [ "${c:-0}" -ge "$2" ] 2>/dev/null; then echo "keep $1 (already $c)" >&2; else add "$1" "$2"; fi
}
restore() { has "$1" && lines+=("$1 = $2"); }   # explicit kernel default for a toggle that was on and is now off (silent when absent)

if [ "$MODE" = revert ]; then
    [ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
    for kv in "net.ipv4.tcp_congestion_control=cubic" "net.core.default_qdisc=fq_codel" "net.core.rmem_max=212992" "net.core.wmem_max=212992" \
              "net.ipv4.tcp_fastopen=1" "net.ipv4.tcp_mtu_probing=0" "net.ipv6.conf.all.disable_ipv6=0" "net.ipv6.conf.default.disable_ipv6=0" \
              "net.ipv4.tcp_tw_reuse=2" "net.ipv4.tcp_fin_timeout=60" "net.ipv4.tcp_keepalive_time=7200" "net.ipv4.tcp_keepalive_intvl=75" \
              "net.ipv4.tcp_keepalive_probes=9" "net.core.netdev_budget=300" "vm.swappiness=60" "vm.vfs_cache_pressure=100" \
              "net.ipv4.tcp_slow_start_after_idle=1" "net.ipv4.tcp_notsent_lowat=4294967295"; do
        k="${kv%%=*}"; has "$k" && sysctl -w "$k=${kv#*=}" >/dev/null 2>&1
    done
    rm -f "$FILE" "$CONF" "$MODPROBE_FILE" && echo "reverted: kernel defaults restored now, $FILE removed"
    [ -f "$STATE" ] && rm -f "$STATE"
    exit 0
fi

mem_kb=$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null || echo 1048576)
EFFECTIVE="$PROFILE"
if [ "$PROFILE" = auto ]; then
    cpus=$(nproc 2>/dev/null || echo 1)
    if [ "$mem_kb" -lt 1500000 ] || [ "$cpus" -lt 2 ] && [ "$mem_kb" -lt 3000000 ]; then EFFECTIVE=low
    elif [ "$mem_kb" -ge 6000000 ] || { [ "$mem_kb" -ge 3500000 ] && [ "$cpus" -ge 4 ]; }; then EFFECTIVE=full
    else EFFECTIVE=medium; fi
fi
case "$EFFECTIVE" in
    low)    UDPBUF=8388608;  TCPMAX=4194304;  SOMAX=1024;  BACKLOG=4096;  SYNQ=2048;  LOWAT=0;      CTMAX=131072;  TWB=262144;  BUDGET=400 ;;
    medium) UDPBUF=8388608;  TCPMAX=8388608;  SOMAX=4096;  BACKLOG=8192;  SYNQ=8192;  LOWAT=131072; CTMAX=262144;  TWB=524288;  BUDGET=500 ;;
    full)   UDPBUF=16777216; TCPMAX=33554432; SOMAX=16384; BACKLOG=32768; SYNQ=16384; LOWAT=131072; CTMAX=1048576; TWB=2000000; BUDGET=600 ;;
esac

# ---- congestion control + queueing: classic cubic + fq_codel. Anything else found on the host (set by an older script or by hand)
# is put back to cubic so every user is treated the same way; fq_codel keeps latency flat when many users share the uplink.
if has net.ipv4.tcp_congestion_control; then
    avail="$(cat /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null)"
    back=reno; case " $avail " in *" cubic "*) back=cubic ;; esac
    add net.ipv4.tcp_congestion_control "$back"
fi
add net.core.default_qdisc fq_codel
# ---- UDP / QUIC buffers
if [ "$UDP" = on ]; then
    addmax net.core.rmem_max "$UDPBUF"; addmax net.core.wmem_max "$UDPBUF"
    add net.ipv4.udp_rmem_min 16384; add net.ipv4.udp_wmem_min 16384
elif [ "$UDP_SAVED" = on ]; then
    restore net.core.rmem_max 212992; restore net.core.wmem_max 212992; restore net.ipv4.udp_rmem_min 4096; restore net.ipv4.udp_wmem_min 4096
fi
addmax net.core.somaxconn "$SOMAX"; addmax net.core.netdev_max_backlog "$BACKLOG"; addmax net.ipv4.tcp_max_syn_backlog "$SYNQ"
add net.ipv4.tcp_slow_start_after_idle 0
add net.ipv4.ip_local_port_range "10240 65535"
addmax fs.file-max 1048576
addmax net.core.optmem_max 65536
# ---- TCP Fast Open / MTU probing / send queue
if [ "$FASTOPEN" = on ]; then add net.ipv4.tcp_fastopen 3; elif [ "$FASTOPEN_SAVED" = on ]; then restore net.ipv4.tcp_fastopen 1; fi
if [ "$MTU" = on ]; then add net.ipv4.tcp_mtu_probing 1; elif [ "$MTU_SAVED" = on ]; then restore net.ipv4.tcp_mtu_probing 0; fi
[ "$LOWAT" -gt 0 ] && add net.ipv4.tcp_notsent_lowat "$LOWAT"   # smaller send queue = lower latency under load
if [ "$TCPMAX" -gt 4194304 ] && has net.ipv4.tcp_rmem; then
    add net.ipv4.tcp_rmem "4096 131072 $TCPMAX"; add net.ipv4.tcp_wmem "4096 65536 $TCPMAX"
fi
# ---- IPv6
if [ "$IPV6" = off ]; then add net.ipv6.conf.all.disable_ipv6 1; add net.ipv6.conf.default.disable_ipv6 1
elif [ "$IPV6_SAVED" = off ]; then restore net.ipv6.conf.all.disable_ipv6 0; restore net.ipv6.conf.default.disable_ipv6 0; fi
# ---- connection tracking: a full table silently drops new flows (bulk pings, QUIC) -> size it, and age idle flows out sooner
HASHSIZE=0
if [ "$CONNTRACK" = on ] && has net.netfilter.nf_conntrack_max; then
    addmax net.netfilter.nf_conntrack_max "$CTMAX"
    add net.netfilter.nf_conntrack_tcp_timeout_established 7200
    add net.netfilter.nf_conntrack_tcp_timeout_time_wait 30
    add net.netfilter.nf_conntrack_tcp_timeout_close_wait 30
    add net.netfilter.nf_conntrack_udp_timeout 60
    add net.netfilter.nf_conntrack_udp_timeout_stream 180
    HASHSIZE=$((CTMAX / 4))
fi
# ---- stability
if [ "$STABILITY" = on ]; then
    add net.ipv4.tcp_tw_reuse 1; add net.ipv4.tcp_fin_timeout 20
    add net.ipv4.tcp_keepalive_time 300; add net.ipv4.tcp_keepalive_intvl 30; add net.ipv4.tcp_keepalive_probes 5
    add net.ipv4.tcp_syncookies 1; addmax net.ipv4.tcp_max_tw_buckets "$TWB"
    addmax net.core.netdev_budget "$BUDGET"
    add vm.swappiness 10; add vm.vfs_cache_pressure 50
elif [ "$STABILITY_SAVED" = on ]; then
    restore net.ipv4.tcp_tw_reuse 2; restore net.ipv4.tcp_fin_timeout 60
    restore net.ipv4.tcp_keepalive_time 7200; restore net.ipv4.tcp_keepalive_intvl 75; restore net.ipv4.tcp_keepalive_probes 9
    restore net.core.netdev_budget 300; restore vm.swappiness 60; restore vm.vfs_cache_pressure 100
fi

if [ "$MODE" = dry ]; then
    echo "# profile=$PROFILE (effective $EFFECTIVE) udp=$UDP fastopen=$FASTOPEN mtu=$MTU ipv6=$IPV6 conntrack=$CONNTRACK stability=$STABILITY"
    printf '%s\n' "${lines[@]}"; exit 0
fi
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
mkdir -p "$(dirname "$FILE")" "$APP_DIR" "$(dirname "$STATE")"
{ echo "# written by marzban-tune (profile=$PROFILE effective=$EFFECTIVE), remove with: marzban-tune --revert"; printf '%s\n' "${lines[@]}"; } >"$FILE.tmp" && mv "$FILE.tmp" "$FILE"
( umask 077; printf 'PROFILE=%s\nUDP=%s\nFASTOPEN=%s\nMTU=%s\nIPV6=%s\nCONNTRACK=%s\nSTABILITY=%s\n' "$PROFILE" "$UDP" "$FASTOPEN" "$MTU" "$IPV6" "$CONNTRACK" "$STABILITY" >"$CONF" )
# conntrack hash buckets can only be set by module parameter: live where the kernel allows it, at boot through modprobe.d
if [ "$HASHSIZE" -gt 0 ]; then
    printf 'options nf_conntrack hashsize=%s\n' "$HASHSIZE" >"$MODPROBE_FILE" 2>/dev/null || true
    [ -w /sys/module/nf_conntrack/parameters/hashsize ] && echo "$HASHSIZE" >/sys/module/nf_conntrack/parameters/hashsize 2>/dev/null
else
    rm -f "$MODPROBE_FILE"
fi
# other sysctl files that force a different congestion control (older scripts, copy-pasted "speed-up" snippets) would win over ours
# after a reboot: switch those lines off (a copy is kept next to the file as *.marzban-bak)
for f in /etc/sysctl.conf /etc/sysctl.d/*.conf /usr/lib/sysctl.d/*.conf; do
    [ -f "$f" ] && [ "$f" != "$FILE" ] || continue
    if grep -Eq '^[[:space:]]*net\.ipv4\.tcp_congestion_control[[:space:]]*=[[:space:]]*[^[:space:]]+' "$f" 2>/dev/null &&
       grep -E '^[[:space:]]*net\.ipv4\.tcp_congestion_control' "$f" | grep -Evq '=[[:space:]]*(cubic|reno)[[:space:]]*$'; then
        [ -w "$f" ] && cp -n "$f" "$f.marzban-bak" 2>/dev/null &&
            sed -i -E '/^[[:space:]]*net\.ipv4\.tcp_congestion_control[[:space:]]*=[[:space:]]*[^[:space:]]+/{/=[[:space:]]*(cubic|reno)[[:space:]]*$/!s/^/# disabled by marzban-tune: /}' "$f"
    fi
done
failed=0; drift=()
for l in "${lines[@]}"; do
    k="${l%% = *}"; v="${l#* = }"
    if sysctl -w "$k=$v" >/dev/null 2>&1; then
        now="$(cur "$k")"; [ "${now// /}" = "${v// /}" ] || drift+=("$k wanted '$v' kernel says '$now'")
    else
        echo "could not set $k (read-only, e.g. inside LXC/OpenVZ)" >&2; failed=$((failed+1))
    fi
done
# default_qdisc only affects NEW interfaces: put fair queueing on the live uplink too (no traffic interruption)
if command -v tc >/dev/null 2>&1; then
    IFACE="$(ip -o route get 1.1.1.1 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)"
    if [ -n "$IFACE" ]; then
        root="$(tc qdisc show dev "$IFACE" 2>/dev/null | head -1)"
        case "$root" in
            *fq_codel*|*cake*|*noqueue*|"") ;;
            qdisc\ mq*) tc qdisc show dev "$IFACE" 2>/dev/null | grep -q fq_codel || tc qdisc replace dev "$IFACE" root fq_codel 2>/dev/null || true ;;
            *) tc qdisc replace dev "$IFACE" root fq_codel 2>/dev/null || true ;;
        esac
    fi
fi
python3 - "$STATE" "$PROFILE" "$EFFECTIVE" "$UDP" "$FASTOPEN" "$MTU" "$IPV6" "$CONNTRACK" "$STABILITY" "${#lines[@]}" "$failed" "${drift[@]+"${drift[@]}"}" <<'PY' 2>/dev/null || true
import json, os, sys, time
p, prof, eff, udp, fo, mtu, v6, ct, st, n, failed = sys.argv[1:12]
d = {"profile": prof, "effective": eff, "udp": udp == "on", "fastopen": fo == "on", "mtu_probing": mtu == "on",
     "ipv6_off": v6 == "off", "conntrack": ct == "on", "stability": st == "on", "settings": int(n), "failed": int(failed),
     "drift": sys.argv[12:], "applied_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
tmp = p + ".tmp"
open(tmp, "w").write(json.dumps(d, indent=1)); os.replace(tmp, p); os.chmod(p, 0o644)
PY
echo "wrote $FILE (profile $PROFILE -> $EFFECTIVE, ${#lines[@]} settings, $failed could not be applied live, ${#drift[@]} differ from what was asked)"
[ ${#drift[@]} -gt 0 ] && printf '  differs: %s\n' "${drift[@]}" >&2
exit 0
