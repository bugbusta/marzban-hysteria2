#!/usr/bin/env bash
# marzban-diagnose: READ-ONLY report of what is on this server (nothing is changed, stopped, or deleted).
# Run it BEFORE installing to see old Marzban / Hysteria leftovers, or any time to share a redacted status.
#   bash marzban-diagnose.sh            (as root, to see everything)
# Secrets (passwords, tokens, keys, uuids) are masked in the output.
set -uo pipefail
APP_DIR="${APP_DIR:-/opt/marzban}"; DATA_DIR="${DATA_DIR:-/var/lib/marzban}"
h() { printf '\n== %s ==\n' "$1"; }
redact() { sed -E 's/((pass(word)?|secret|token|key|auth|obfs)[A-Za-z_]*[[:space:]]*[=:][[:space:]]*"?)[^"[:space:],]+/\1***/Ig; s/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/<uuid>/g'; }
[ "$(id -u)" -eq 0 ] || echo "note: not root, some checks will be incomplete"

h "system"; . /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown} | kernel $(uname -r) | $(nproc) cpu | $(awk '/MemTotal/{printf "%d MB", $2/1024}' /proc/meminfo) RAM"
df -h / 2>/dev/null | tail -n1 | awk '{print "disk /: "$3" used of "$2" ("$5")"}'
h "docker"; if command -v docker >/dev/null 2>&1; then docker --version; docker compose version 2>/dev/null | head -n1
  docker ps -a --format 'container {{.Names}}  image={{.Image}}  {{.Status}}' 2>/dev/null | head -30
  docker images --format 'image {{.Repository}}:{{.Tag}}  {{.Size}}' 2>/dev/null | grep -i -E 'marzban|hysteria|xray' | head
else echo "docker is NOT installed (the installer will install it)"; fi

h "Marzban"
for d in $(printf "%s\n" "$APP_DIR" /opt/marzban /root/marzban | awk '!s[$0]++'); do [ -f "$d/docker-compose.yml" ] && { echo "install dir: $d"; [ -f "$d/src/VERSION" ] && { v="$(cat "$d/src/VERSION")"; echo "edition: $v"; grep -Eq "image:[[:space:]]*marzban-hysteria2:$v\\b" "$d/docker-compose.yml" || echo "WARNING: docker-compose.yml points at a different image tag than edition $v - the container may be running OLD code. Fix: marzban-update apply   (or set the image tag to marzban-hysteria2:$v and run: marzban restart)"; }; grep -E '^\s*image:' "$d/docker-compose.yml" | head -3; }; done
if [ -f "$DATA_DIR/db.sqlite3" ] && command -v python3 >/dev/null 2>&1; then
  python3 - "$DATA_DIR/db.sqlite3" <<'PY'
import os, sqlite3, sys
p = sys.argv[1]
print("sqlite db: %s (%.1f MB)" % (p, os.path.getsize(p) / 1048576))
try:
    c = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    for q, l in (("select count(*) from users", "users"), ("select count(*) from admins", "admins"), ("select version_num from alembic_version", "alembic revision")):
        try: print("  %s: %s" % (l, c.execute(q).fetchone()[0]))
        except Exception as e: print("  %s: n/a (%s)" % (l, e))
except Exception as e:
    print("  could not open read-only:", e)
PY
else echo "no SQLite database at $DATA_DIR"; fi
[ -f "$APP_DIR/.env" ] && { echo ".env (masked):"; grep -v '^\s*#' "$APP_DIR/.env" | grep -v '^\s*$' | redact | sed 's/^/  /' | head -40; }
ls -1 /root/marzban-backups 2>/dev/null | head -10 | sed 's/^/backup: /'

h "performance (who uses the RAM / CPU right now)"
free -m 2>/dev/null | awk 'NR<=2 {print}'
echo "top memory consumers on the host:"; ps -eo rss,pcpu,args --sort=-rss 2>/dev/null | head -n 9 | awk 'NR==1{print "  RSS(KB)  CPU%  COMMAND"} NR>1{r=$1; c=$2; $1=""; $2=""; printf "  %-8s %-5s %s\n", r, c, substr($0,1,70)}'
if command -v docker >/dev/null 2>&1; then echo "containers:"; docker stats --no-stream --format '  {{.Name}}: cpu {{.CPUPerc}}  mem {{.MemUsage}} ({{.MemPerc}})' 2>/dev/null | head -10; fi
echo "established connections: $(ss -Htn state established 2>/dev/null | wc -l) tcp, $(ss -Hun 2>/dev/null | wc -l) udp sockets"
echo "TCP congestion control: $(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null) / qdisc $(sysctl -n net.core.default_qdisc 2>/dev/null)"
echo "swap used: $(free -m | awk '/Swap/{print $3" MB of "$2" MB"}')   (heavy swap = the usual cause of ping spikes and slowness)"
if [ -f "$DATA_DIR/db.sqlite3" ] && command -v python3 >/dev/null 2>&1; then
  python3 - "$DATA_DIR/db.sqlite3" <<'PY'
import sqlite3, sys
try:
    c = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
    for t in ("users", "node_user_usages", "node_usages", "user_devices", "device_events"):
        try: print("  rows %-20s %s" % (t, c.execute("select count(*) from %s" % t).fetchone()[0]))
        except Exception: pass
    import json
    bad = 0
    for typ, st in c.execute("select type, settings from proxies"):
        try: d = json.loads(st) if isinstance(st, str) else (st or {})
        except Exception: d = None
        key = "id" if str(typ).lower() in ("vmess", "vless") else "password"
        if not isinstance(d, dict) or (str(typ).lower() != "hysteria2" and not d.get(key)): bad += 1
    print("  proxy rows with a missing/empty credential: %d%s" % (bad, "  <- cause of 'Trojan password is not specified'; restart the panel, it repairs them (clients then refresh the subscription)" if bad else ""))
except Exception as e: print("  db not readable:", e)
PY
fi
echo "slow background jobs in the last hour: $( (docker logs --since 1h marzban 2>&1 || true) | grep -c slow-job)"

h "old Hysteria leftovers (outside Marzban)"
found=0
if command -v systemctl >/dev/null 2>&1; then systemctl list-unit-files --no-legend 2>/dev/null | awk '$1 ~ /hysteria/ {print $1}' | while read -r u; do echo "unit $u: $(systemctl is-active "$u" 2>/dev/null)"; done; fi
for p in /etc/hysteria /etc/hysteria2 /usr/local/bin/hysteria /usr/local/bin/hysteria2 /usr/bin/hysteria /opt/hysteria /opt/hysteria2 /root/hysteria /root/.hysteria /var/lib/hysteria /root/hysteria_manager.py /root/hysteria-manager; do [ -e "$p" ] && { echo "path $p"; found=1; }; done
pgrep -a -f 'hysteria' 2>/dev/null | grep -v -E 'pgrep|marzban-diagnose|/hysteria2/config.yaml' | cut -c1-120 | sed 's/^/process /'
pgrep -f '/hysteria2/config.yaml' >/dev/null 2>&1 && echo "(the hysteria process using .../hysteria2/config.yaml is Marzban's own Hysteria 2, not a leftover)"
docker ps -a --filter name=hysteria --format 'container {{.Names}} {{.Status}}' 2>/dev/null
crontab -l 2>/dev/null | grep -i hysteria | sed 's/^/cron: /'
command -v iptables >/dev/null 2>&1 && iptables-save 2>/dev/null | grep -i -E 'hysteria|dpt:(443|8443)' | head -5 | sed 's/^/iptables: /'
[ -f "$DATA_DIR/xray_config.json" ] && python3 -c "
import json,sys
c=json.load(open('$DATA_DIR/xray_config.json'))
for i in c.get('inbounds',[]): print('xray inbound:',i.get('tag'),i.get('protocol'),i.get('port'))" 2>/dev/null
[ "$found" -eq 0 ] && echo "(no standalone Hysteria files found)"

h "listening ports"
if command -v ss >/dev/null 2>&1; then ss -H -lntu 2>/dev/null | awk '{print $1, $5}' | sort -u | head -40; fi

h "network tuning"
for k in net.ipv4.tcp_congestion_control net.core.default_qdisc net.core.rmem_max net.core.wmem_max net.ipv6.conf.all.disable_ipv6 net.ipv4.tcp_fastopen; do printf '%s = %s\n' "$k" "$(cat /proc/sys/$(echo $k | tr . /) 2>/dev/null || echo n/a)"; done
[ -f /etc/sysctl.d/99-marzban.conf ] && echo "marzban-tune profile file present" || echo "marzban-tune profile file not present"
h "firewall (UDP/TCP must allow your Hysteria 2 port)"; command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | head -8 || echo "ufw not installed"
echo; echo "Done. Nothing was modified."
