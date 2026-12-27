#!/usr/bin/env bash
# Marzban v0.8.4 + Hysteria 2 installer.
#
#   sudo bash install.sh install [options]
#   sudo bash -c "$(curl -sL https://<your-host>/install.sh)" @ install [options]     (see README: needs MARZBAN_H2_TARBALL_URL)
#
# On first install it asks whether you have a Marzban backup (the tar.gz produced by `marzban backup`):
#   ./db_backup.sqlite | ./db_backup.sql, ./.env, ./docker-compose.yml, ./marzban_data/{certs,xray_config.json,db.sqlite3,...}
# When you give its path the installer restores database, .env, compose file, certificates, xray config and
# the domains found in it, builds the Hysteria 2 enabled image and starts everything.
#
# Options:
#   --backup PATH           restore from this backup archive (or a directory holding backup_*.tar.gz)
#   --no-backup             do not ask, fresh install
#   --database TYPE         fresh install only: sqlite (default) | mysql | mariadb
#   --hysteria-port PORT    UDP port for Hysteria 2 (default 8443; prompted when interactive)
#   --hysteria-domain NAME  use this domain + its certificate from the backup (instead of quick mode)
#   --hysteria-sni NAME     quick mode (default): only an SNI is needed; self-signed certificate + pin, Salamander
#                           obfuscation, camouflage proxy and the public IPv4 are set up automatically (like Blitz)
#   --hysteria-public-ip IP quick mode: public IPv4 to put in links (default: detected)
#   --no-obfs               quick mode: do not enable Salamander obfuscation
#   --no-hysteria-setup     do not pre-fill Hysteria 2 settings (configure them in the dashboard)
#   --no-start              prepare everything but do not start the containers
#   --keep-ipv6             do not disable IPv6 on this host (default: IPv6 is switched off, IPv4 only)
#   --update-repo OWNER/NAME  GitHub repository the auto-updater follows (can also be set later in the panel: System -> Updates)
#   --update-channel release|branch   follow GitHub releases (default) or a branch;  --update-branch NAME (default main)
#   --no-auto-update        keep the updater installed but do not apply updates by itself
#   --no-tune               do not apply the host network tuning (QUIC/UDP buffers, queueing, limits)
#   --google-api-seed FILE  JSON with the first-boot settings of the dashboard's "Google API" section (bot token, admin IDs,
#                           Google keys, ...). Also picked up automatically from ./google_api_seed.json next to this script.
#                           Without one the installer asks (interactive) for the Telegram bot token + admin IDs.
#   --no-google-api         do not pre-configure the Google API section
#   --happ-id ID            Happ Provider ID (asked interactively when omitted; an ID found in an old marzban-happ setup or in
#                           the existing .env is offered as the default). Written to .env as HAPP_PROVIDER_ID; change it later
#                           with `marzban happ id NEW_ID` or in the panel (Groups -> Branding -> Happ)
#   --no-happ               do not ask for / set a Happ Provider ID
#   --tune-profile P        low | medium | full | auto (default auto, chosen by RAM)
#   --keep-old-hysteria     do not offer to clean up leftovers of an earlier standalone Hysteria
#   --no-existing-check     do not look for / back up an already installed Marzban
#   --repo OWNER/NAME       download this edition from your GitHub (latest release, else default branch) when no local source
#                           is present, and make it the repo the panel's updater follows (curl ... | bash -s -- --repo you/repo)
#   --ask-hysteria          ask the Hysteria 2 questions (SNI, port, mode); default is fully automatic
#   --yes                   never prompt, use defaults
#   --source DIR            source tree to install (default: the directory of this script)
#
# Environment: INSTALL_DIR (/opt) DATA_ROOT (/var/lib) BIN_DIR (/usr/local/bin) APP_NAME (marzban)
#              SKIP_DEPS=1 (do not install packages/docker)  MARZBAN_H2_TARBALL_URL / MARZBAN_H2_SHA256
set -Eeuo pipefail
REPO_DL="${REPO_DL:-0}"; ASK_H2="${ASK_H2:-0}"

APP_NAME="${APP_NAME:-marzban}"
INSTALL_DIR="${INSTALL_DIR:-/opt}"
DATA_ROOT="${DATA_ROOT:-/var/lib}"
BIN_DIR="${BIN_DIR:-/usr/local/bin}"
APP_DIR="$INSTALL_DIR/$APP_NAME"
DATA_DIR="$DATA_ROOT/$APP_NAME"
COMPOSE_FILE="$APP_DIR/docker-compose.yml"
ENV_FILE="$APP_DIR/.env"
IMAGE_TAG="marzban-hysteria2:0.8.4"   # replaced by marzban-hysteria2:<VERSION> once the source is known
BACKUP_ROOT="${BACKUP_ROOT:-/root/marzban-backups}"
CONTAINER_DATA="/var/lib/marzban"
TS="$(date +%Y%m%d%H%M%S)"

GA_SEED=""; NO_GA=0; KEEP_IPV6=0; BACKUP_ARG=""; NO_BACKUP=0; DB_TYPE="sqlite"; H2_PORT=""; H2_DOMAIN=""; H2_SNI=""; H2_PUBLIC_IP=""; H2_NO_OBFS=0; NO_H2=0; NO_START=0; ASSUME_YES=0; SRC_ARG=""
UPD_REPO=""; UPD_CHANNEL="release"; UPD_BRANCH="main"; UPD_AUTO="on"; NO_TUNE=0; TUNE_PROFILE="auto"; KEEP_OLD_H2=0; NO_EXISTING=0
EX_DIR=""; EX_DATA=""
HAPP_ID=""; NO_HAPP=0; SRC_PRIVATE=""
WORK=""; COMPOSE=""

c() { local code="$1"; shift; if [ -t 1 ]; then printf '\033[%sm%s\033[0m\n' "$code" "$*"; else printf '%s\n' "$*"; fi; }
info() { c 36 "==> $*"; }
ok()   { c 32 "    $*"; }
warn() { c 33 "WARNING: $*"; }
die()  { c 31 "ERROR: $*" >&2; exit 1; }
OLD_STACK_STOPPED=0; OLD_STACK_HINT=""
LOW_PRIO=(); command -v nice >/dev/null 2>&1 && LOW_PRIO=(nice -n 15); command -v ionice >/dev/null 2>&1 && LOW_PRIO+=(ionice -c3)
RB_IMAGE=""; EX_MOVED=""
on_exit() {
    local rc=$? line="${1:-?}"
    trap - EXIT; set +e
    if [ $rc -ne 0 ]; then
        if [ "$OLD_STACK_STOPPED" = 1 ]; then
            c 31 "Installer stopped (exit $rc, line $line). The OLD Marzban stack had already been stopped; putting it back now." >&2
            bring_old_back >&2 || c 31 "Could not restart the old Marzban by itself. Your data and the backup are intact. Bring it back with: $OLD_STACK_HINT" >&2
        else c 31 "Installer stopped (exit $rc, line $line). Nothing that was running has been stopped." >&2; fi
    fi
    [ -n "$WORK" ] && rm -rf "$WORK"
    exit $rc
}
trap 'on_exit "${BASH_LINENO[0]:-?}"' EXIT

panel_answers() { # does the panel accept connections? follows the operator's address, port or unix socket
    local uds host port
    uds="$(env_get "$ENV_FILE" UVICORN_UDS 2>/dev/null || true)"
    if [ -n "$uds" ]; then [ -S "${uds/#$CONTAINER_DATA/$DATA_DIR}" ]; return; fi
    port="$(env_get "$ENV_FILE" UVICORN_PORT 2>/dev/null || true)"; host="$(env_get "$ENV_FILE" UVICORN_HOST 2>/dev/null || true)"
    case "$host" in ""|0.0.0.0|localhost|::) host=127.0.0.1 ;; esac
    (exec 3<>"/dev/tcp/$host/${port:-8000}") 2>/dev/null
}
wait_panel() { # wait_panel SECONDS
    local end=$((SECONDS + $1))
    while [ $SECONDS -lt $end ]; do
        [ -n "$($COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" ps --status running -q marzban 2>/dev/null | head -n1)" ] && panel_answers && return 0
        sleep 2
    done
    return 1
}
bring_old_back() { # after a failure: the old files, data and image return to their places and the old panel starts. Nothing is deleted.
    local pre="$APP_DIR.pre-install-$TS"
    [ -f "$COMPOSE_FILE" ] && $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" down >/dev/null 2>&1
    if [ -d "$DATA_DIR.pre-restore-$TS" ]; then
        [ -e "$DATA_DIR" ] && { mv "$DATA_DIR" "$DATA_DIR.failed-$TS" || return 1; }
        mv "$DATA_DIR.pre-restore-$TS" "$DATA_DIR" || return 1
    fi
    [ -n "$RB_IMAGE" ] && docker tag "$RB_IMAGE" "$IMAGE_TAG" >/dev/null 2>&1
    if [ -n "$EX_MOVED" ]; then
        mv "$EX_MOVED" "$EX_DIR" || return 1
        ( cd "$EX_DIR" && $COMPOSE -f "$EX_DIR/docker-compose.yml" up -d --no-build ) || return 1
        c 32 "The old Marzban is running again from $EX_DIR, with all of its users and links."; return 0
    fi
    [ -f "$pre/docker-compose.yml" ] || { [ -f "$COMPOSE_FILE" ] && [ -n "$EX_DIR" ] || return 1; }
    [ -f "$pre/docker-compose.yml" ] && { cp -a "$pre/docker-compose.yml" "$COMPOSE_FILE" || return 1; [ -f "$pre/.env" ] && cp -a "$pre/.env" "$ENV_FILE"; }
    if [ -d "$pre/src" ]; then [ -e "$APP_DIR/src" ] && mv "$APP_DIR/src" "$APP_DIR/src.failed-$TS"; mv "$pre/src" "$APP_DIR/src"; fi
    $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" up -d --no-build --force-recreate || return 1
    if wait_panel "${PANEL_WAIT:-180}"; then c 32 "The old Marzban is running again, with all of its users and links."; else return 1; fi
}
verify_data() { python3 -I "$APP_DIR/src/scripts/verify_data.py" "$@"; }   # before/after comparison, see that file

# ---------------------------------------------------------------- prompts (work under `curl | bash` too)
interactive() { [ "$ASSUME_YES" -eq 0 ] && { [ -t 0 ] || ( exec </dev/tty ) 2>/dev/null; }; }   # -r /dev/tty is true even with no terminal; really open it
ask() { # ask "question" default -> echoes answer
    local q="$1" def="${2:-}" ans=""
    if ! interactive; then echo "$def"; return; fi
    if [ -t 0 ]; then read -r -p "$q" ans || true; else read -r -p "$q" ans </dev/tty || true; fi
    echo "${ans:-$def}"
}
yesno() { local a; a="$(ask "$1" "$2")"; [[ "$a" =~ ^[Yy] ]]; }

# ---------------------------------------------------------------- args
parse_args() {
    [ "${1:-}" = "install" ] && shift
    while [ $# -gt 0 ]; do
        case "$1" in
            --google-api-seed) GA_SEED="${2:?--google-api-seed needs a file}"; shift 2 ;;
            --no-google-api) NO_GA=1; shift ;;
            --backup) BACKUP_ARG="${2:?--backup needs a path}"; shift 2 ;;
            --no-backup) NO_BACKUP=1; shift ;;
            --database) DB_TYPE="${2:?}"; shift 2 ;;
            --hysteria-port) H2_PORT="${2:?}"; shift 2 ;;
            --hysteria-domain) H2_DOMAIN="${2:?}"; shift 2 ;;
            --hysteria-sni) H2_SNI="${2:?}"; shift 2 ;;
            --hysteria-public-ip) H2_PUBLIC_IP="${2:?}"; shift 2 ;;
            --no-obfs) H2_NO_OBFS=1; shift ;;
            --no-hysteria-setup) NO_H2=1; shift ;;
            --no-start) NO_START=1; shift ;;
            --keep-ipv6) KEEP_IPV6=1; shift ;;
            --yes|-y) ASSUME_YES=1; shift ;;
            --source) SRC_ARG="${2:?}"; shift 2 ;;
            --update-repo) UPD_REPO="${2:?}"; shift 2 ;;
            --update-channel) UPD_CHANNEL="${2:?}"; shift 2 ;;
            --update-branch) UPD_BRANCH="${2:?}"; shift 2 ;;
            --no-auto-update) UPD_AUTO="off"; shift ;;
            --no-tune) NO_TUNE=1; shift ;;
            --happ-id|--happ-provider-id) HAPP_ID="${2:?--happ-id needs the Provider ID}"; shift 2 ;;
            --no-happ) NO_HAPP=1; shift ;;
            --tune-profile) TUNE_PROFILE="${2:?}"; shift 2 ;;
            --keep-old-hysteria) KEEP_OLD_H2=1; shift ;;
            --no-existing-check) NO_EXISTING=1; shift ;;
            --repo) UPD_REPO="${2:?--repo needs OWNER/NAME}"; REPO_DL=1; shift 2 ;;
            --ask-hysteria) ASK_H2=1; shift ;;
            -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0 ;;
            --version|--dev) shift; [ "${1:-}" != "" ] && [[ "${1:-}" != --* ]] && shift; warn "--version/--dev are ignored: this installer builds Marzban 0.8.4 from its own source tree" ;;
            *) die "Unknown option: $1 (see --help)" ;;
        esac
    done
    case "$DB_TYPE" in sqlite|mysql|mariadb) ;; *) die "--database must be sqlite, mysql or mariadb" ;; esac
    if [ -n "$HAPP_ID" ]; then valid_happ_id "$HAPP_ID" || die "invalid --happ-id (4-64 characters: letters, digits, - and _)"; fi
    if [ -n "$H2_PORT" ]; then [[ "$H2_PORT" =~ ^[0-9]+$ ]] && [ "$H2_PORT" -ge 1 ] && [ "$H2_PORT" -le 65535 ] || die "invalid --hysteria-port"; fi
}

# ---------------------------------------------------------------- environment
disable_ipv6() {
    [ "$KEEP_IPV6" -eq 1 ] && return 0
    [ "${SKIP_DEPS:-0}" = 1 ] && return 0
    # never cut the connection this very installer is running over, and never take the only address a server has
    local peer="${SSH_CONNECTION%% *}"
    if [[ "$peer" == *:* && "$peer" != ::ffff:* ]]; then warn "you are connected over IPv6: IPv6 stays on"; KEEP_IPV6=1; return 0; fi
    if command -v ip >/dev/null 2>&1 && [ -z "$(ip -4 route show default 2>/dev/null)" ]; then warn "this server has no IPv4 route: IPv6 stays on"; KEEP_IPV6=1; return 0; fi
    info "Disabling IPv6 on this host (IPv4 only; use --keep-ipv6 to skip)"
    printf '%s\n' '# written by the Marzban + Hysteria 2 installer: IPv6 is not used' \
        'net.ipv6.conf.all.disable_ipv6 = 1' 'net.ipv6.conf.default.disable_ipv6 = 1' >/etc/sysctl.d/99-marzban-no-ipv6.conf
    sysctl -q -p /etc/sysctl.d/99-marzban-no-ipv6.conf >/dev/null 2>&1 || warn "could not apply the IPv6 setting now (it applies after a reboot)"
    grep -q '^precedence ::ffff:0:0/96' /etc/gai.conf 2>/dev/null || echo 'precedence ::ffff:0:0/96  100' >>/etc/gai.conf 2>/dev/null || true
}

check_root() { [ "$(id -u)" -eq 0 ] || die "Run as root (sudo)."; }

pkg_install() {
    [ "${SKIP_DEPS:-0}" = 1 ] && { warn "SKIP_DEPS=1: not installing $*"; return; }
    if command -v apt-get >/dev/null 2>&1; then apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
    elif command -v dnf >/dev/null 2>&1; then dnf install -y -q "$@"
    elif command -v yum >/dev/null 2>&1; then yum install -y -q "$@"
    elif command -v pacman >/dev/null 2>&1; then pacman -S --noconfirm --needed "$@"
    elif command -v apk >/dev/null 2>&1; then apk add --no-cache "$@"
    else die "No supported package manager found; install: $*"; fi
}

need_cmd() { command -v "$1" >/dev/null 2>&1 || pkg_install "${2:-$1}"; command -v "$1" >/dev/null 2>&1 || die "$1 is required"; }

ensure_dependencies() {
    for t in curl tar jq openssl python3; do need_cmd "$t"; done
    if ! command -v docker >/dev/null 2>&1; then
        [ "${SKIP_DEPS:-0}" = 1 ] && die "docker is required"
        info "Installing Docker"
        curl -fsSL https://get.docker.com | sh
    fi
    if docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"
    elif command -v docker-compose >/dev/null 2>&1; then COMPOSE="docker-compose"
    else install_compose_plugin; docker compose version >/dev/null 2>&1 && COMPOSE="docker compose" || die "docker compose is required (could not install it automatically)"; fi
}

install_compose_plugin() {
    [ "${SKIP_DEPS:-0}" = 1 ] && return 0
    info "Installing the Docker Compose plugin"
    # 1) distro / Docker repo packages (names differ between distributions)
    for pkg in docker-compose-plugin docker-compose-v2; do
        docker compose version >/dev/null 2>&1 && return 0
        pkg_install "$pkg" >/dev/null 2>&1 || true
    done
    docker compose version >/dev/null 2>&1 && return 0
    # 2) official standalone plugin binary from GitHub releases
    local arch; case "$(uname -m)" in x86_64|amd64) arch=x86_64 ;; aarch64|arm64) arch=aarch64 ;; armv7l) arch=armv7 ;; *) return 0 ;; esac
    local dest=/usr/local/lib/docker/cli-plugins
    mkdir -p "$dest"
    curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-$arch" -o "$dest/docker-compose" || return 0
    chmod +x "$dest/docker-compose"
}

download_repo() { # download the latest release (else the default branch) of OWNER/NAME from GitHub
    local repo="$1" api="${GITHUB_API:-https://api.github.com}" url="" tag=""
    [[ "$repo" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || die "--repo must look like OWNER/NAME (got: $repo)"
    mkdir -p "$WORK/dl"
    info "Downloading $repo from GitHub"
    if curl -fsSL "$api/repos/$repo/releases/latest" -o "$WORK/dl/rel.json" 2>/dev/null; then
        url="$(jq -r '.tarball_url // empty' "$WORK/dl/rel.json" 2>/dev/null)"; tag="$(jq -r '.tag_name // empty' "$WORK/dl/rel.json" 2>/dev/null)"
    fi
    [ -n "$url" ] || { url="$api/repos/$repo/tarball"; warn "no GitHub release found; using the default branch"; }
    curl -fsSL "$url" -o "$WORK/dl/src.tar.gz" || die "could not download $repo (is the repository public and does it exist?)"
    tar -xzf "$WORK/dl/src.tar.gz" -C "$WORK/dl" --no-same-owner || die "the downloaded archive is not a valid tar.gz"
    SRC="$(dirname "$(find "$WORK/dl" -maxdepth 3 -name Dockerfile -print -quit)")"
    [ -f "$SRC/Dockerfile" ] || die "$repo does not contain this edition (no Dockerfile / app/hysteria2)"
    ok "downloaded ${tag:-default branch} of $repo (transport is HTTPS; no checksum is published for GitHub source archives)"
}

resolve_source() {
    local here=""
    [ -f "${BASH_SOURCE[0]:-}" ] && here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -n "$SRC_ARG" ]; then SRC="$SRC_ARG"
    elif [ -n "${MARZBAN_H2_SRC:-}" ]; then SRC="$MARZBAN_H2_SRC"
    elif [ -n "$here" ] && [ -f "$here/Dockerfile" ] && [ -d "$here/app/hysteria2" ]; then SRC="$here"
    elif [ -n "${MARZBAN_H2_TARBALL_URL:-}" ]; then
        info "Downloading source from $MARZBAN_H2_TARBALL_URL"
        mkdir -p "$WORK/dl"; curl -fsSL "$MARZBAN_H2_TARBALL_URL" -o "$WORK/dl/src.tar.gz" || die "download failed"
        if [ -n "${MARZBAN_H2_SHA256:-}" ]; then
            echo "$MARZBAN_H2_SHA256  $WORK/dl/src.tar.gz" | sha256sum -c - >/dev/null || die "checksum mismatch for the downloaded source"
        else warn "MARZBAN_H2_SHA256 not set: the downloaded archive is not verified"; fi
        tar -xzf "$WORK/dl/src.tar.gz" -C "$WORK/dl" --no-same-owner
        SRC="$(dirname "$(find "$WORK/dl" -maxdepth 3 -name Dockerfile -print -quit)")"
    elif [ "$REPO_DL" -eq 1 ] || [ -n "${UPD_REPO:-}" ]; then
        download_repo "$UPD_REPO"
    else
        die "Source tree not found. Run this script from the unpacked release directory, or pass --repo OWNER/NAME (or set MARZBAN_H2_SRC / MARZBAN_H2_TARBALL_URL)."
    fi
    [ -f "$SRC/Dockerfile" ] && [ -d "$SRC/app/hysteria2" ] && [ -f "$SRC/scripts/marzban.sh" ] || die "$SRC is not a Marzban Hysteria 2 source tree"
}

# ---------------------------------------------------------------- .env helpers (format: KEY = value)
env_get() { # file key
    awk -v k="$2" 'BEGIN{FS="="} /^[[:space:]]*#/ {next} { key=$1; gsub(/[[:space:]]/,"",key); if (key==k) { sub(/^[^=]*=[[:space:]]*/,""); v=$0 } } END{ gsub(/^"|"$/,"",v); print v }' "$1"
}
env_set() { # file key value  (value written verbatim; quote it yourself)
    local f="$1" k="$2" v="$3" tmp
    tmp="$(mktemp)"
    if grep -Eq "^[[:space:]]*#?[[:space:]]*${k}[[:space:]]*=" "$f" 2>/dev/null; then
        K="$k" V="$v" awk '
            BEGIN{k=ENVIRON["K"]; v=ENVIRON["V"]; done=0}
            { line=$0; t=line; sub(/^[[:space:]]*#?[[:space:]]*/,"",t);
              split(t,a,/[[:space:]]*=/);
              if (!done && a[1]==k && t ~ /=/) { print k " = " v; done=1 } else print line }' "$f" >"$tmp"
        # uncommented duplicates of the key after the first are left as they were
    else
        cat "$f" >"$tmp" 2>/dev/null || true
        [ -s "$tmp" ] && [ -n "$(tail -c1 "$tmp")" ] && printf '\n' >>"$tmp"
        printf '%s = %s\n' "$k" "$v" >>"$tmp"
    fi
    cat "$tmp" >"$f"; rm -f "$tmp"
}

# ---------------------------------------------------------------- backup handling
scan_backups() { # newest first; only files that look like Marzban backups
    local roots=("$BACKUP_ROOT" /root "$PWD" "${SCAN_BACKUP_EXTRA:-}") d f
    [ -n "${H2_SCAN_ROOT:-}" ] && roots=("$H2_SCAN_ROOT/backups")
    for d in "${roots[@]}"; do
        [ -n "$d" ] && [ -d "$d" ] || continue
        for f in "$d"/backup_*.tar.gz "$d"/pre-install-*.tar.gz "$d"/marzban-backup*.tar.gz; do
            [ -f "$f" ] && echo "$f"
        done
    done | sort -u | xargs -r ls -1t 2>/dev/null || true
}
BK=""            # extracted backup directory
BK_DB_KIND=""    # sqlite | sql | ""
BK_DB_FILE=""

find_backup_file() {
    local p="$1"; p="${p/#\~/$HOME}"
    if [ -d "$p" ]; then p="$(ls -1t "$p"/backup_*.tar.gz "$p"/*.tar.gz 2>/dev/null | head -n1 || true)"; fi
    [ -f "$p" ] || return 1
    echo "$p"
}

validate_archive() {
    local f="$1" listing names
    tar -tzf "$f" >/dev/null 2>&1 || { warn "$f is not a readable .tar.gz archive"; return 1; }
    names="$(tar -tzf "$f")"
    if grep -Eq '(^/|(^|/)\.\.(/|$))' <<<"$names"; then warn "archive contains absolute paths or '..' - refusing"; return 1; fi
    listing="$(tar -tzvf "$f")"
    if awk '{t=substr($1,1,1); if (t!="-" && t!="d") bad=1} END{exit !bad}' <<<"$listing"; then
        warn "archive contains links or special files - refusing"; return 1
    fi
    grep -Eq '(^|/)(\.env|marzban_data/|db_backup\.(sqlite|sql))' <<<"$names" || { warn "this does not look like a Marzban backup (no .env, marzban_data or db_backup.*)"; return 1; }
}

sqlite_ok() { python3 - "$1" "${2:-admins}" <<'PY'
import sqlite3, sys
try:
    c = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
    ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    tables = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
    sys.exit(0 if ok and sys.argv[2] in tables else 1)
except Exception:
    sys.exit(1)
PY
}

extract_backup() {
    local f="$1"
    BK="$WORK/backup"; mkdir -p "$BK"
    tar -xzf "$f" -C "$BK" --no-same-owner --no-same-permissions
    info "Backup contents:"
    ( cd "$BK" && find . -maxdepth 3 \( -type f -o -type d \) | sort | sed 's/^/      /' | head -60 )
    BK_DB_KIND=""; BK_DB_FILE=""
    if [ -f "$BK/db_backup.sql" ]; then BK_DB_KIND="sql"; BK_DB_FILE="$BK/db_backup.sql"; fi
    if [ -z "$BK_DB_KIND" ]; then
        for cand in "$BK/db_backup.sqlite" "$BK/marzban_data/db.sqlite3"; do
            if [ -f "$cand" ] && sqlite_ok "$cand"; then BK_DB_KIND="sqlite"; BK_DB_FILE="$cand"; break
            elif [ -f "$cand" ]; then warn "$(basename "$cand") failed the SQLite integrity check, trying the next copy"; fi
        done
    fi
    [ -n "$BK_DB_KIND" ] || warn "No usable database in the backup - Marzban will start with an empty database"
    return 0
}

# ---------------------------------------------------------------- files
copy_source() {
    info "Installing source to $APP_DIR/src"
    local new="$APP_DIR/src.new-$TS"
    rm -rf "$new"; mkdir -p "$new"      # complete copy first, then one rename: SRC may be $APP_DIR/src itself, and old files must not linger
    # the two private files (bot keys, old Drive links) belong to $DATA_DIR only, never to the image source
    ( cd "$SRC" && tar --exclude='./google_api_seed.json*' --exclude='./integrations/gdrive-bot/recovery_links.json' \
        --exclude='./.git' --exclude='./node_modules' --exclude='./app/dashboard/node_modules' \
        --exclude='./tests' --exclude='__pycache__' --exclude='*.pyc' --exclude='./.env' --exclude='./.pytest_cache' -cf - . ) \
        | ( cd "$new" && tar -xf - ) || die "could not copy the source"
    chmod -R u=rwX,go=rX "$new"
    if [ -d "$APP_DIR/src" ]; then
        [ "$SRC" -ef "$APP_DIR/src" ] && SRC_PRIVATE="$APP_DIR/src.old-$TS" || SRC_PRIVATE="$SRC"
        mv "$APP_DIR/src" "$APP_DIR/src.old-$TS"
    fi
    mv "$new" "$APP_DIR/src"
    [ -n "${SRC_PRIVATE:-}" ] && [ "$SRC_PRIVATE" != "$SRC" ] && SRC="$APP_DIR/src"
    return 0
}

private_file() { # private_file NAME -> path of a private file shipped with the source (empty when there is none)
    local d; for d in "$SRC" "${SRC_PRIVATE:-}"; do [ -n "$d" ] && [ -f "$d/$1" ] && { echo "$d/$1"; return 0; }; done; return 0
}

render_compose_fresh() { # db_type
    local db="$1"
    cat >"$COMPOSE_FILE" <<EOF
services:
  marzban:
    build:
      context: ./src
    image: $IMAGE_TAG
    restart: always
    env_file: .env
    network_mode: host
    volumes:
      - $CONTAINER_DATA:$CONTAINER_DATA
      - $CONTAINER_DATA/logs:/var/lib/marzban-node
EOF
    # the host paths always equal the container paths when DATA_ROOT is the default; keep them explicit
    sed -i "s#^      - $CONTAINER_DATA:#      - $DATA_DIR:#; s#^      - $CONTAINER_DATA/logs:#      - $DATA_DIR/logs:#" "$COMPOSE_FILE"
    case "$db" in
    mysql|mariadb)
        local svc="$db" image healthcheck
        if [ "$db" = mariadb ]; then
            image="mariadb:lts"
            healthcheck='["CMD", "healthcheck.sh", "--connect", "--innodb_initialized"]'
        else
            image="mysql:lts"
            healthcheck='["CMD", "mysqladmin", "ping", "-h", "127.0.0.1", "-u", "marzban", "--password=${MYSQL_PASSWORD}"]'
        fi
        cat >>"$COMPOSE_FILE" <<EOF
    depends_on:
      $svc:
        condition: service_healthy

  $svc:
    image: $image
    env_file: .env
    network_mode: host
    restart: always
    environment:
      MYSQL_ROOT_PASSWORD: \${MYSQL_ROOT_PASSWORD}
      MYSQL_ROOT_HOST: '%'
      MYSQL_DATABASE: \${MYSQL_DATABASE}
      MYSQL_USER: \${MYSQL_USER}
      MYSQL_PASSWORD: \${MYSQL_PASSWORD}
    command:
      - --bind-address=127.0.0.1
      - --character_set_server=utf8mb4
      - --collation_server=utf8mb4_unicode_ci
      - --host-cache-size=0
      - --innodb-open-files=1024
      - --innodb-buffer-pool-size=256M
      - --innodb-log-file-size=64M
      - --general_log=0
      - --slow_query_log=1
      - --slow_query_log_file=/var/lib/mysql/slow.log
      - --long_query_time=2
    volumes:
      - $DATA_DIR/mysql:/var/lib/mysql
    healthcheck:
      test: $healthcheck
      start_period: 10s
      interval: 10s
      timeout: 5s
      retries: 30
EOF
        ;;
    esac
}

rand_pw() { python3 -c "import secrets,string;print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(20)))"; }

fresh_env() {
    cp "$APP_DIR/src/.env.example" "$ENV_FILE"
    env_set "$ENV_FILE" XRAY_JSON "\"$CONTAINER_DATA/xray_config.json\""
    if [ "$DB_TYPE" = sqlite ]; then
        env_set "$ENV_FILE" SQLALCHEMY_DATABASE_URL "\"sqlite:///$CONTAINER_DATA/db.sqlite3\""
    else
        local pw root; pw="$(rand_pw)"; root="$(rand_pw)"
        {
            echo ""; echo "# Database configuration"
            echo "MYSQL_ROOT_PASSWORD=$root"; echo "MYSQL_DATABASE=marzban"; echo "MYSQL_USER=marzban"; echo "MYSQL_PASSWORD=$pw"
        } >>"$ENV_FILE"
        env_set "$ENV_FILE" SQLALCHEMY_DATABASE_URL "\"mysql+pymysql://marzban:${pw}@127.0.0.1:3306/marzban\""
    fi
    mkdir -p "$DATA_DIR"
    [ -f "$DATA_DIR/xray_config.json" ] || cp "$APP_DIR/src/xray_config.json" "$DATA_DIR/xray_config.json"
}

h2_env() {
    grep -q '^[[:space:]]*HYSTERIA2_ENABLED' "$ENV_FILE" || {
        {
            echo ""
            echo "# Hysteria 2 (managed from the dashboard; see README-HYSTERIA2.md)"
            echo "HYSTERIA2_ENABLED = True"
            echo "HYSTERIA2_DATA_DIR = \"$CONTAINER_DATA/hysteria2\""
        } >>"$ENV_FILE"
    }
}

compose_from_backup() {
    # reuse the backup's compose (keeps mysql/mariadb services and custom settings), only the marzban image changes
    local src="$BK/docker-compose.yml"
    if [ ! -f "$src" ]; then render_compose_fresh "$DB_TYPE"; return; fi
    if grep -q 'context: ./src' "$src"; then
        # an earlier edition's compose pins its OWN image tag (e.g. marzban-hysteria2:1.7.0): without this the freshly built
        # image would be ignored and the container would keep running the old code
        sed -E "s#^([[:space:]]+image:[[:space:]]*)marzban-hysteria2:[^[:space:]]+#\1$IMAGE_TAG#" "$src" >"$COMPOSE_FILE"
    elif grep -Eq '^[[:space:]]+image:[[:space:]]*(gozargah/marzban|marzban-hysteria2)' "$src"; then
        sed -E "s#^([[:space:]]+)image:[[:space:]]*(gozargah/marzban|marzban-hysteria2)[^[:space:]]*#\1build:\n\1  context: ./src\n\1image: $IMAGE_TAG#" "$src" >"$COMPOSE_FILE"
    else
        warn "the backup's docker-compose.yml has no recognisable marzban image line; generating a standard one"
        render_compose_fresh "$DB_TYPE"; return
    fi
    if [ "$DATA_DIR" != "$CONTAINER_DATA" ]; then sed -i "s#^\([[:space:]]*- \)$CONTAINER_DATA\(/logs\)\?:#\1$DATA_DIR\2:#" "$COMPOSE_FILE"; fi
}

# A restored compose file may bind-mount host files over the application code (e.g. /opt/marzban/custom/share.py ->
# /code/app/subscription/share.py). Those files are not part of `marzban backup`; Docker would create empty
# directories for them and fail, and they would also shadow the Hysteria 2 code. Disable such mounts (and any
# other bind mount whose host path does not exist) - the original compose is kept in restore-<ts>/.
sanitize_compose_mounts() {
    local tmp line src dst n=0
    tmp="$(mktemp)"
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" =~ ^[[:space:]]*-[[:space:]]+[\"\']?([^[:space:]:\"\']+):([^[:space:]:\"\']+)(:[A-Za-z,]+)?[\"\']?[[:space:]]*$ ]]; then
            src="${BASH_REMATCH[1]}"; dst="${BASH_REMATCH[2]}"
            if [[ "$src" == /* ]] && { [[ "$dst" == /code/* ]] || { [[ "$src" != "$DATA_DIR"* ]] && [ ! -e "$src" ]; }; }; then
                warn "disabled bind mount $src -> $dst (host file is not part of the backup / would shadow the Hysteria 2 code)"
                printf '    # disabled by installer: %s\n' "$(sed -E 's/^[[:space:]]+//' <<<"$line")" >>"$tmp"
                n=$((n+1)); continue
            fi
        fi
        printf '%s\n' "$line" >>"$tmp"
    done <"$COMPOSE_FILE"
    cat "$tmp" >"$COMPOSE_FILE"; rm -f "$tmp"
    [ "$n" -eq 0 ] || ok "$n custom mount(s) disabled; original: $APP_DIR/restore-$TS/docker-compose.original.yml"
}

detect_db_type_from_compose() {
    if grep -Eq 'image:[[:space:]]*mariadb' "$COMPOSE_FILE"; then DB_TYPE=mariadb
    elif grep -Eq 'image:[[:space:]]*mysql' "$COMPOSE_FILE"; then DB_TYPE=mysql
    else DB_TYPE=sqlite; fi
}

normalize_env() {
    local f="$1"
    [ -s "$f" ] && [ -n "$(tail -c1 "$f")" ] && printf '\n' >>"$f"
    # a comment line with a setting glued to its end, e.g. "# X = 30XRAY_EXECUTABLE_PATH=..." (still a comment)
    sed -i -E 's/^(#.*[0-9"'"'"'a-z])((XRAY|SQLALCHEMY|UVICORN|HYSTERIA2)_[A-Z_]*=)/\1\n#\2/' "$f"
}

# `marzban backup` leaves out xray-core/, so a restored .env can point at an Xray binary that no longer exists.
# In that case use the Xray that is bundled in the image (same defaults as Marzban itself).
fix_xray_paths() {
    local var def val rel
    for pair in "XRAY_EXECUTABLE_PATH:/usr/local/bin/xray" "XRAY_ASSETS_PATH:/usr/local/share/xray"; do
        var="${pair%%:*}"; def="${pair#*:}"; val="$(env_get "$ENV_FILE" "$var")"
        [ -n "$val" ] || continue
        if [[ "$val" == "$CONTAINER_DATA"/* ]]; then
            rel="${val#"$CONTAINER_DATA"/}"
            if [ ! -e "$DATA_DIR/$rel" ]; then
                warn "$var=$val does not exist after the restore (xray-core is not part of backups); using the Xray bundled in the image: $def"
                env_set "$ENV_FILE" "$var" "\"$def\""
            fi
        fi
    done
}

restore_files() {
    info "Restoring files from the backup"
    mkdir -p "$APP_DIR/restore-$TS"
    cp -a "$BK/.env" "$APP_DIR/restore-$TS/.env.original" 2>/dev/null || true
    cp -a "$BK/docker-compose.yml" "$APP_DIR/restore-$TS/docker-compose.original.yml" 2>/dev/null || true

    # ---- data directory (certs, xray config, hysteria2 state, ...). Existing data is moved aside, never deleted.
    if [ -d "$DATA_DIR" ] && [ -n "$(ls -A "$DATA_DIR" 2>/dev/null)" ]; then
        mv "$DATA_DIR" "$DATA_DIR.pre-restore-$TS"; ok "existing $DATA_DIR moved to $DATA_DIR.pre-restore-$TS"
    fi
    mkdir -p "$DATA_DIR"
    [ -d "$BK/marzban_data" ] && cp -a "$BK/marzban_data/." "$DATA_DIR/"
    # the Drive bot database must be sound: a damaged copy is set aside (the bot then rebuilds from the panel mirror / its own backups)
    if [ -f "$DATA_DIR/gdrive-bot/data.db" ] && ! sqlite_ok "$DATA_DIR/gdrive-bot/data.db" subscriptions; then
        mv "$DATA_DIR/gdrive-bot/data.db" "$DATA_DIR/gdrive-bot/data.db.damaged-$TS"; rm -f "$DATA_DIR/gdrive-bot/data.db-wal" "$DATA_DIR/gdrive-bot/data.db-shm"
        warn "the Drive bot database in the backup was damaged; set aside, the bot will rebuild it from the panel"
    fi
    [ -f "$DATA_DIR/xray_config.json" ] || { warn "backup has no xray_config.json - using the default one"; cp "$APP_DIR/src/xray_config.json" "$DATA_DIR/xray_config.json"; }
    if [ -d "$DATA_DIR/certs" ]; then
        find "$DATA_DIR/certs" -type d -exec chmod 755 {} +
        find "$DATA_DIR/certs" -type f -exec chmod 644 {} +
        { grep -rl -- 'PRIVATE KEY' "$DATA_DIR/certs" 2>/dev/null || true; } | while read -r f; do chmod 600 "$f"; done
        ok "$(find "$DATA_DIR/certs" -type f | wc -l) certificate file(s) restored to $DATA_DIR/certs"
    fi
    rm -f "$DATA_DIR/db.sqlite3-wal" "$DATA_DIR/db.sqlite3-shm"

    # ---- .env and compose
    cp "$BK/.env" "$ENV_FILE" 2>/dev/null || { warn "backup has no .env - generating a fresh one"; fresh_env; }
    normalize_env "$ENV_FILE"
    compose_from_backup
    sanitize_compose_mounts
    detect_db_type_from_compose
    env_set "$ENV_FILE" XRAY_JSON "\"$CONTAINER_DATA/xray_config.json\""
    h2_env
    fix_xray_paths

    # ---- database
    if [ "$DB_TYPE" = sqlite ]; then
        local url rel target
        url="$(env_get "$ENV_FILE" SQLALCHEMY_DATABASE_URL)"
        if [[ "$url" == sqlite:////var/lib/marzban/* ]]; then rel="${url#sqlite:////var/lib/marzban/}"
        else
            [ -n "$url" ] && warn "SQLALCHEMY_DATABASE_URL ($url) is outside the data volume; using $CONTAINER_DATA/db.sqlite3"
            rel="db.sqlite3"; env_set "$ENV_FILE" SQLALCHEMY_DATABASE_URL "\"sqlite:///$CONTAINER_DATA/db.sqlite3\""
        fi
        target="$DATA_DIR/$rel"
        if [ "$BK_DB_KIND" = sqlite ]; then
            mkdir -p "$(dirname "$target")"; cp -f "$BK_DB_FILE" "$target"
            ok "database restored: $(basename "$BK_DB_FILE") -> $target"
        elif [ "$BK_DB_KIND" = sql ]; then
            die "The backup contains an SQL dump but its compose/.env describe SQLite. Restore manually."
        fi
    else
        [ "$BK_DB_KIND" = sql ] || warn "SQL database expected but db_backup.sql is missing; the database will start empty"
    fi
    [ -f "$DATA_DIR/hysteria2/secrets.json" ] && chmod 600 "$DATA_DIR/hysteria2/secrets.json" || true
    return 0
}

import_sql_dump() {
    [ "$DB_TYPE" != sqlite ] && [ "$BK_DB_KIND" = sql ] || return 0
    local svc="$DB_TYPE" cid root dbn i status
    root="$(env_get "$ENV_FILE" MYSQL_ROOT_PASSWORD)"; dbn="$(env_get "$ENV_FILE" MYSQL_DATABASE)"; dbn="${dbn:-marzban}"
    info "Starting $svc and importing the SQL dump"
    $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" up -d "$svc"
    cid="$($COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" ps -q "$svc")"
    for i in $(seq 1 90); do
        status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || echo unknown)"
        [ "$status" = healthy ] && break; sleep 2
    done
    [ "$status" = healthy ] || die "$svc did not become healthy; see: $COMPOSE -f $COMPOSE_FILE logs $svc"
    local client=mysql
    [ "$DB_TYPE" = mariadb ] && docker exec "$cid" sh -c 'command -v mariadb' >/dev/null 2>&1 && client=mariadb
    if [ "$DB_TYPE" = mariadb ]; then
        docker exec -i -e MYSQL_PWD="$root" "$cid" "$client" -uroot <"$BK_DB_FILE" || die "SQL import failed"
    else
        docker exec -i -e MYSQL_PWD="$root" "$cid" "$client" -uroot "$dbn" <"$BK_DB_FILE" || die "SQL import failed"
    fi
    ok "SQL dump imported"
}


# ---------------------------------------------------------------- existing Marzban: find, back up, check
src_version() { tr -d ' \r\n' <"$SRC/VERSION" 2>/dev/null || echo "0.8.4"; }

detect_existing() { # sets EX_DIR (compose dir) and EX_DATA (host data dir) when a Marzban install is found
    EX_DIR=""; EX_DATA=""
    local cand cid wd
    if [ -f "$COMPOSE_FILE" ]; then EX_DIR="$APP_DIR"
    elif command -v docker >/dev/null 2>&1; then
        cid="$(docker ps -a --format '{{.ID}} {{.Image}}' 2>/dev/null | awk '{ split($2, a, ":"); if (tolower(a[1]) ~ /(^|\/)marzban(-hysteria2)?$/) { print $1; exit } }')"
        if [ -n "$cid" ]; then
            wd="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' "$cid" 2>/dev/null || true)"
            [ -n "$wd" ] && [ -f "$wd/docker-compose.yml" ] && EX_DIR="$wd"
        fi
    fi
    for cand in "$DATA_DIR" /var/lib/marzban; do
        [ -f "$cand/db.sqlite3" ] || [ -f "$cand/xray_config.json" ] && { EX_DATA="$cand"; break; }
    done
    if [ -n "$EX_DIR" ] && [ -z "$EX_DATA" ]; then
        EX_DATA="$(grep -Eo '[^[:space:]:"-]+:/var/lib/marzban([[:space:]]|$)' "$EX_DIR/docker-compose.yml" 2>/dev/null | head -n1 | cut -d: -f1)"
        [ -d "$EX_DATA" ] || EX_DATA="$DATA_DIR"
    fi
    [ -n "$EX_DIR$EX_DATA" ]
}

existing_summary() {
    local dbf users="?" img="" ver=""
    dbf="$EX_DATA/db.sqlite3"
    [ -f "$dbf" ] && users="$(python3 - "$dbf" <<'PY' 2>/dev/null || echo '?'
import sqlite3, sys
c = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
print(c.execute("select count(*) from users").fetchone()[0])
PY
)"
    command -v docker >/dev/null 2>&1 && img="$(docker ps -a --format '{{.Image}}' 2>/dev/null | grep -i marzban | head -n1 || true)"
    [ -f "$EX_DIR/src/VERSION" ] && ver="$(tr -d ' \r\n' <"$EX_DIR/src/VERSION")"
    info "Found an existing Marzban: dir=${EX_DIR:-?} data=${EX_DATA:-?} image=${img:-?} ${ver:+edition=$ver }users=$users"
}

# Same layout as `marzban backup`, so the normal restore path can consume it. The live SQLite file is copied with the
# SQLite online-backup API (consistent even while the panel writes); the old stack is only stopped afterwards.
auto_backup_existing() {
    local out="$BACKUP_ROOT/pre-install-$TS.tar.gz" b="$WORK/exbk" env_f="${EX_DIR:+$EX_DIR/.env}" cmp_f="${EX_DIR:+$EX_DIR/docker-compose.yml}"
    rm -rf "$b"
    mkdir -p "$b/marzban_data" "$BACKUP_ROOT"; chmod 700 "$BACKUP_ROOT"
    [ -f "$env_f" ] && cp -a "$env_f" "$b/.env"
    [ -f "$cmp_f" ] && cp -a "$cmp_f" "$b/docker-compose.yml"
    local url; url="$(env_get "$b/.env" SQLALCHEMY_DATABASE_URL 2>/dev/null || true)"
    if [ -z "$url" ] || [[ "$url" == sqlite* ]]; then
        local live="$EX_DATA/db.sqlite3"
        if [[ "$url" == sqlite:////* ]]; then live="${url#sqlite:///}"; [[ "$live" == /var/lib/marzban/* ]] && live="$EX_DATA/${live#/var/lib/marzban/}"; fi
        if [ -f "$live" ]; then
            python3 - "$live" "$b/db_backup.sqlite" <<'PY' || die "could not back up the SQLite database"
import sqlite3, sys
s = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=60); d = sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()
PY
            sqlite_ok "$b/db_backup.sqlite" || die "the backup copy of your database failed its integrity check; stopping before touching anything"
        elif [ -n "$url" ] && [ -n "$(ls "$EX_DATA"/*.sqlite3 "$EX_DATA"/*.db 2>/dev/null)" ]; then
            die "your .env names the database $live, but it is not there, while other database files exist in $EX_DATA; stopping so that no user gets lost"
        else warn "no SQLite database found at $live"; fi
    else
        local svc; svc="$(grep -Eo '^  (mysql|mariadb):' "$cmp_f" 2>/dev/null | head -n1 | tr -d ' :')"
        [ -n "$svc" ] || die "MySQL/MariaDB database detected but its compose service was not found; cannot back it up safely"
        ( cd "$EX_DIR" && $COMPOSE -f "$cmp_f" exec -T "$svc" sh -c 'mysqldump --single-transaction --routines --triggers -u root -p"$MYSQL_ROOT_PASSWORD" --databases "${MYSQL_DATABASE:-marzban}" 2>/dev/null || mariadb-dump --single-transaction --routines --triggers -u root -p"$MYSQL_ROOT_PASSWORD" --databases "${MYSQL_DATABASE:-marzban}"' </dev/null ) >"$b/db_backup.sql" \
            || die "database dump failed"
        grep -q 'CREATE TABLE' "$b/db_backup.sql" || die "the database dump looks empty; stopping"
    fi
    if [ -d "$EX_DATA" ]; then
        ( cd "$EX_DATA" && tar --exclude='./db.sqlite3*' --exclude='./mysql' --exclude='./logs' --exclude='./update' --exclude='./gdrive-bot/data.db*' -cf - . ) | ( cd "$b/marzban_data" && tar -xf - )
    fi
    if [ -f "$EX_DATA/gdrive-bot/data.db" ]; then   # the Drive bot's live SQLite file: consistent copy, never a raw file copy
        mkdir -p "$b/marzban_data/gdrive-bot"
        python3 - "$EX_DATA/gdrive-bot/data.db" "$b/marzban_data/gdrive-bot/data.db" <<'PY' || { warn "the Drive bot database could not be copied consistently; copying its files as they are"; cp -a "$EX_DATA"/gdrive-bot/data.db* "$b/marzban_data/gdrive-bot/" || die "the Google Drive links could not be backed up; stopping before touching anything"; }
import sqlite3, sys
s = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=60); d = sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()
PY
    fi
    ( cd "$b" && tar -czf "$out.part" . ) && mv -f "$out.part" "$out" || die "could not write $out"
    chmod 600 "$out"
    ok "backup written: $out  (keep it; it restores with: install.sh install --backup $out)"
    AUTO_BACKUP_FILE="$out"
}

# Refuse to run our (0.8.4-based) code on a database from a newer/different Marzban schema: alembic would fail or corrupt.
check_db_compat() { # path-to-sqlite
    local db="$1"
    [ -f "$db" ] || return 0
    python3 - "$db" "$SRC/app/db/migrations/versions" <<'PY'
import glob, re, sqlite3, sys
db, vdir = sys.argv[1:3]
known = set()
for f in glob.glob(vdir + "/*.py"):
    m = re.search(r"^revision\s*(?::\s*\w+\s*)?=\s*['\"]([0-9A-Za-z_]+)['\"]", open(f).read(), re.M)
    if m:
        known.add(m.group(1))
try:
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    rows = c.execute("select version_num from alembic_version").fetchall()
except Exception:
    sys.exit(0)  # no alembic table: a fresh/unknown database, the migrations will create what is missing
unknown = [r[0] for r in rows if r[0] not in known]
if unknown:
    print("database revision %s is not known to this edition" % ", ".join(unknown))
    sys.exit(3)
PY
}

check_upstream_version() {
    [ "${SKIP_DEPS:-0}" = 1 ] && return 0
    local ours="0.8.4" latest
    latest="$(curl -fsSL --max-time 8 -H 'Accept: application/vnd.github+json' https://api.github.com/repos/Gozargah/Marzban/releases/latest 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("tag_name","").lstrip("v"))' 2>/dev/null || true)"
    if [ -z "$latest" ]; then info "Upstream Marzban version could not be checked (GitHub unreachable); continuing"; return 0; fi
    if [ "$latest" != "$ours" ] && [ "$(printf '%s\n%s\n' "$latest" "$ours" | sort -V | tail -n1)" = "$latest" ]; then
        warn "A newer upstream Marzban exists: v$latest (this edition is built on v$ours, with Hysteria 2, Device Limit and the updater added)."
        yesno "    Continue with this edition anyway? (Y/n) " Y || die "Aborted (nothing was changed)"
    else
        ok "Marzban base version is current (v$ours). Xray core is fetched at its latest release while the image is built."
    fi
}

# ---------------------------------------------------------------- leftovers of an earlier standalone Hysteria
OLD_ACTIVE=(); OLD_DEAD=(); OLD_PATHS=(); OLD_UNITS=(); OLD_CONTAINERS=(); OLD_PIDS=()
scan_old_hysteria() {
    OLD_ACTIVE=(); OLD_DEAD=(); OLD_PATHS=(); OLD_UNITS=(); OLD_CONTAINERS=(); OLD_PIDS=()
    local u p c pid state
    local live=1; [ -n "${H2_SCAN_ROOT:-}" ] && live=0     # tests: look only at the fake root, never at the real host's services/processes
    if [ "$live" -eq 1 ] && command -v systemctl >/dev/null 2>&1; then
        while read -r u _; do
            [ -n "$u" ] || continue
            case "$u" in marzban*) continue ;; esac
            OLD_UNITS+=("$u"); state="$(systemctl is-active "$u" 2>/dev/null || true)"
            if [ "$state" = active ]; then OLD_ACTIVE+=("service $u (running)"); else OLD_DEAD+=("service $u ($state)"); fi
        done < <(systemctl list-unit-files --no-legend 2>/dev/null | awk '$1 ~ /hysteria/ {print $1}')
    fi
    for p in /etc/hysteria /etc/hysteria2 /usr/local/bin/hysteria /usr/local/bin/hysteria2 /usr/bin/hysteria /opt/hysteria /opt/hysteria2 \
             /root/hysteria /root/.hysteria /var/lib/hysteria /root/hysteria_manager.py /root/hysteria-manager; do
        [ -e "${H2_SCAN_ROOT:-}$p" ] && OLD_PATHS+=("${H2_SCAN_ROOT:-}$p")   # H2_SCAN_ROOT is only set by the tests
    done
    for pid in $([ "$live" -eq 1 ] && pgrep -x 'hysteria|hysteria2|hysteria-linux-amd64|hysteria-linux-arm64' 2>/dev/null || true); do
        grep -qE 'docker|containerd|kubepods' "/proc/$pid/cgroup" 2>/dev/null && continue   # inside a container: handled below
        OLD_PIDS+=("$pid"); OLD_ACTIVE+=("process $pid ($(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | cut -c1-80))")
    done
    if [ "$live" -eq 1 ] && command -v docker >/dev/null 2>&1; then
        while read -r c state; do
            [ -n "$c" ] || continue; OLD_CONTAINERS+=("$c")
            if [[ "$state" == Up* ]]; then OLD_ACTIVE+=("container $c (running)"); else OLD_DEAD+=("container $c ($state)"); fi
        done < <(docker ps -a --filter name=hysteria --format '{{.Names}} {{.Status}}' 2>/dev/null || true)
    fi
    [ "$live" -eq 1 ] && crontab -l 2>/dev/null | grep -qi hysteria && OLD_DEAD+=("cron entries mentioning hysteria (root crontab)")
    return 0
}

report_old_hysteria() {
    scan_old_hysteria
    if [ ${#OLD_ACTIVE[@]} -eq 0 ] && [ ${#OLD_DEAD[@]} -eq 0 ] && [ ${#OLD_PATHS[@]} -eq 0 ]; then ok "no leftovers of an older standalone Hysteria found"; return 1; fi
    info "Earlier Hysteria installation found outside Marzban:"
    local x; for x in "${OLD_ACTIVE[@]}"; do echo "      RUNNING  $x"; done
    for x in "${OLD_DEAD[@]}"; do echo "      leftover $x"; done
    for x in "${OLD_PATHS[@]}"; do echo "      file     $x"; done
    return 0
}

cleanup_old_hysteria() {
    [ "$KEEP_OLD_H2" -eq 1 ] && return 0
    report_old_hysteria || return 0
    local keep="$BACKUP_ROOT/old-hysteria-$TS" x
    # 1) running things first: they may be serving real users (e.g. a Blitz panel), so the default is to leave them alone
    if [ ${#OLD_ACTIVE[@]} -gt 0 ]; then
        warn "Some of it is RUNNING. Stopping it disconnects everyone using it right now (and frees the UDP port for the new Hysteria 2)."
        if yesno "    Stop and remove the RUNNING old Hysteria too? (y/N) " N; then STOP_ACTIVE=1; else STOP_ACTIVE=0; ok "leaving the running one untouched; choose another UDP port for the new Hysteria 2"; fi
    else STOP_ACTIVE=0; fi
    yesno "    Back up the old files to $keep and remove the leftovers? (Y/n) " Y || { ok "leaving the leftovers"; return 0; }
    mkdir -p "$keep"; chmod 700 "$BACKUP_ROOT" "$keep"
    local SAFE_TO_REMOVE=()
    for x in "${OLD_PATHS[@]}"; do
        # one unique target per path (several old installs share base names like "hysteria"); only verified copies may be removed later
        if cp -a "$x" "$keep/$(tr '/' '_' <<<"${x#/}")" 2>/dev/null; then SAFE_TO_REMOVE+=("$x"); else warn "could not back up $x - it will NOT be removed"; fi
    done
    for x in "${OLD_UNITS[@]}"; do
        local state; state="$(systemctl is-active "$x" 2>/dev/null || true)"
        if [ "$state" = active ] && [ "$STOP_ACTIVE" -ne 1 ]; then continue; fi
        cp -a "/etc/systemd/system/$x" "$keep/" 2>/dev/null || cp -a "/lib/systemd/system/$x" "$keep/" 2>/dev/null || true
        systemctl disable --now "$x" >/dev/null 2>&1 || true
        rm -f "/etc/systemd/system/$x" "/etc/systemd/system/multi-user.target.wants/$x" "/etc/systemd/system/multi-user.target.wants/${x%.service}@"* 2>/dev/null || true
    done
    [ "$STOP_ACTIVE" -eq 1 ] && for x in "${OLD_PIDS[@]}"; do kill "$x" 2>/dev/null || true; done
    for x in "${OLD_CONTAINERS[@]}"; do
        local cs; cs="$(docker inspect -f '{{.State.Running}}' "$x" 2>/dev/null || echo false)"
        if [ "$cs" = true ] && [ "$STOP_ACTIVE" -ne 1 ]; then continue; fi
        docker inspect "$x" >"$keep/container-$x.json" 2>/dev/null || true
        docker rm -f "$x" >/dev/null 2>&1 || true   # volumes are not removed
    done
    [ -z "${H2_SCAN_ROOT:-}" ] && { crontab -l 2>/dev/null >"$keep/root-crontab.txt" || true; }
    if [ -z "${H2_SCAN_ROOT:-}" ] && crontab -l 2>/dev/null | grep -qi hysteria; then crontab -l 2>/dev/null | grep -vi hysteria | crontab - 2>/dev/null || true; fi
    systemctl daemon-reload >/dev/null 2>&1 || true
    if [ "$STOP_ACTIVE" -eq 1 ] || [ ${#OLD_ACTIVE[@]} -eq 0 ]; then
        for x in "${SAFE_TO_REMOVE[@]}"; do case "$x" in */hysteria_manager.py) ;; *) rm -rf "$x" ;; esac; done
    else
        ok "binaries/configs of the still-running Hysteria are kept; only stopped leftovers were removed"
    fi
    ok "old Hysteria leftovers cleaned; copies are in $keep"
}

# ---------------------------------------------------------------- helpers: updater, host tuning, compose limits
patch_compose_limits() { # ulimits + log rotation for the marzban service (a growing docker log is a classic disk filler)
    [ -f "$COMPOSE_FILE" ] || return 0
    python3 - "$COMPOSE_FILE" <<'PY' || warn "could not add ulimits/log rotation to docker-compose.yml (left as is)"
import re, sys
p = sys.argv[1]
lines = open(p).read().split("\n")
out, in_marz, done = [], False, False
for i, l in enumerate(lines):
    m = re.match(r"^  ([A-Za-z0-9_.-]+):\s*$", l)
    if m:
        if in_marz and not done:
            pass
        in_marz = (m.group(1) == "marzban")
    out.append(l)
    if in_marz and not done and re.match(r"^    restart:", l):
        block = "\n".join(lines)
        seg_start = block.find("  marzban:")
        seg = block[seg_start:]
        nxt = re.search(r"\n  [A-Za-z0-9_.-]+:\s*\n", seg[10:])
        seg = seg[: nxt.start() + 10] if nxt else seg
        add = []
        if "ulimits:" not in seg:
            add += ["    ulimits:", "      nofile:", "        soft: 1048576", "        hard: 1048576"]
        if "logging:" not in seg:
            add += ["    logging:", "      driver: json-file", "      options:", '        max-size: "10m"', '        max-file: "3"']
        out += add
        done = True
open(p, "w").write("\n".join(out))
PY
}

limit_journal() { # journald disk sınırı: 500M, en az 1G boş alan, 7 gün
    [ "${SKIP_DEPS:-0}" = 1 ] && return 0
    command -v journalctl >/dev/null 2>&1 || return 0
    mkdir -p /etc/systemd/journald.conf.d
    printf '[Journal]\nSystemMaxUse=500M\nSystemKeepFree=1G\nMaxRetentionSec=7day\n' >/etc/systemd/journald.conf.d/limits.conf
    systemctl restart systemd-journald || { warn "journald could not be restarted"; return 0; }
    journalctl --rotate >/dev/null 2>&1 || true
    journalctl --vacuum-size=500M --vacuum-time=7d >/dev/null 2>&1 || true
    ok "journald limited to 500M / 7 days"
}

install_helpers() {
    limit_journal
    info "Installing the updater and host-tuning helpers"
    mkdir -p "$DATA_DIR/update" "$BIN_DIR"
    install -m 755 "$APP_DIR/src/scripts/marzban-update.sh" "$BIN_DIR/marzban-update"
    install -m 755 "$APP_DIR/src/scripts/marzban-tune.sh" "$BIN_DIR/marzban-tune"
    install -m 755 "$APP_DIR/src/scripts/marzban-diagnose.sh" "$BIN_DIR/marzban-diagnose" 2>/dev/null || true
    ok "installed marzban-update, marzban-tune, marzban-diagnose in $BIN_DIR"
    local repo="$UPD_REPO"
    if [ -z "$repo" ] && interactive; then
        echo "    Auto-update: the server can follow a GitHub repository of your own (owner/name) and update itself."
        repo="$(ask "    GitHub repository for updates (empty = set it later in the panel: System > Updates): " "")"
    fi
    export APP_DIR DATA_DIR BIN_DIR
    if [ -n "$repo" ]; then
        "$BIN_DIR/marzban-update" set-repo "$repo" --channel "$UPD_CHANNEL" --branch "$UPD_BRANCH" --auto "$UPD_AUTO" >/dev/null && ok "update repository: $repo ($UPD_CHANNEL)" || warn "invalid repository '$repo' (use owner/name); set it later in the panel"
    else
        ok "no update repository yet (the panel has an empty field for it)"
    fi
    "$BIN_DIR/marzban-update" install-timer || warn "could not install the update timer"
    if [ "$NO_TUNE" -eq 0 ]; then
        if [ "${SKIP_DEPS:-0}" = 1 ]; then :; elif yesno "    Apply host network tuning (QUIC/UDP buffers, fair queueing, file limits; reversible with: marzban-tune --revert)? (Y/n) " Y; then
            "$BIN_DIR/marzban-tune" apply --profile "$TUNE_PROFILE" $([ "$KEEP_IPV6" -eq 1 ] && echo "--ipv6 keep") || warn "host tuning reported problems (see above)"
        fi
    fi
}

# ---------------------------------------------------------------- Happ
# Happ is part of the panel itself (app/subscription/happ.py): the installer only asks for the Provider ID and writes it to
# .env. The earlier stand-alone helpers (marzban-happ / marzban-yama-bekci / marzban-service timers) patched share.py inside the
# image and would re-add the lines a second time on top of the built-in ones, so they are switched off and moved aside.
HAPP_UNIT_DIR="${HAPP_UNIT_DIR:-/etc/systemd/system}"
HAPP_OLD_ROOT="${HAPP_OLD_ROOT:-/root}"
HAPP_OLD_CONF="${HAPP_OLD_CONF:-/etc/marzban-happ}"
HAPP_OLD_STATE="${HAPP_OLD_STATE:-/var/lib/marzban-happ}"
HAPP_OLD_SELF="${HAPP_OLD_SELF:-/usr/local/sbin/marzban-happ}"
HAPP_OLD_TIMERS=(marzban-happ.timer marzban-yama-bekci.timer marzban-service.timer)
HAPP_ARCHIVE=""

# ---------------------------------------------------------------- Google API section (first-boot seed)
setup_google_api() { # writes $DATA_DIR/google_api_seed.json; the panel applies it once at its first start
    [ "$NO_GA" -eq 1 ] && return 0
    local dst="$DATA_DIR/google_api_seed.json" src="" tok="" ids="" lang="tr"
    mkdir -p "$DATA_DIR"
    if [ -n "$GA_SEED" ]; then src="$GA_SEED"; [ -f "$src" ] || die "--google-api-seed: $src not found"
    elif [ -n "$(private_file google_api_seed.json)" ]; then src="$(private_file google_api_seed.json)"
    elif [ -f "$(dirname "$0")/google_api_seed.json" ]; then src="$(dirname "$0")/google_api_seed.json"; fi
    if [ -n "$src" ]; then
        python3 -c "import json,sys;d=json.load(open(sys.argv[1]));assert isinstance(d,dict)" "$src" || die "invalid seed file: $src"
        install -m 600 "$src" "$dst"; ok "Google API settings will be applied at the first start (from $src)"; return 0
    fi
    [ -f "$dst" ] && { ok "Google API seed already present: $dst"; return 0; }
    interactive || return 0
    yesno "Pre-configure the Google API / Telegram bot section now?" "y" || { ok "skipped (configure later: dashboard -> menu -> Google API)"; return 0; }
    tok="$(ask "Telegram bot token (from @BotFather, empty = later)" "")"
    ids="$(ask "Allowed Telegram IDs (comma separated, empty = later)" "")"
    lang="$(ask "Bot language: tr (Turkce) or tm (Turkmence)" "tr")"
    [[ "$lang" =~ ^(tr|tm)$ ]] || lang="tr"
    python3 - "$dst" "$tok" "$ids" "$lang" <<'PY'
import json, re, sys
dst, tok, ids, lang = sys.argv[1:5]
d = {"bot_language": lang, "enabled": True, "include_happ_headers": True}
if re.fullmatch(r"\d{6,12}:[A-Za-z0-9_-]{30,60}", tok.strip()): d["bot_token"] = tok.strip()
nums = [int(x) for x in re.split(r"[\s,;]+", ids) if x.isdigit()]
if nums: d["admin_ids"] = nums
json.dump(d, open(dst, "w"), ensure_ascii=False, indent=2)
PY
    chmod 600 "$dst"; ok "wrote $dst"
}

setup_google_bot() { # unified: the Drive bot runs as a second compose service next to the panel; nothing is asked
    [ "$NO_GA" -eq 1 ] && return 0
    [ -d "$SRC/integrations/gdrive-bot" ] || return 0
    local bd="$DATA_DIR/gdrive-bot" f blk
    mkdir -p "$bd"; chmod 700 "$bd"
    # names and Drive file ids of links that were already handed out: the bot takes them over, so those links keep working
    f="$(private_file integrations/gdrive-bot/recovery_links.json)"
    if [ -n "$f" ] && [ ! -f "$bd/recovery_links.json" ]; then install -m 600 "$f" "$bd/recovery_links.json"; ok "old Google Drive links will be kept"; fi
    grep -q '^[[:space:]]*GOOGLE_BOT_PROVISION' "$ENV_FILE" || {
        { echo ""; echo "# Google Drive bot: the panel prepares the bot's login (see integrations/gdrive-bot/README.md)"
          echo "GOOGLE_BOT_PROVISION = 1"; echo "GOOGLE_BOT_DIR = \"$CONTAINER_DATA/gdrive-bot\""; } >>"$ENV_FILE"; }
    if grep -q '^  gdrive-bot:' "$COMPOSE_FILE"; then ok "bot service already in docker-compose.yml"; return 0; fi
    blk="$(mktemp)"
    cat >"$blk" <<EOF
  gdrive-bot:
    image: $IMAGE_TAG
    restart: always
    network_mode: host
    working_dir: /code/integrations/gdrive-bot
    command: ["python", "supervisor.py"]
    environment:
      PYTHONUNBUFFERED: "1"
      MALLOC_ARENA_MAX: "2"
      MZBOT_CONFIG: $CONTAINER_DATA/gdrive-bot/config.json
      MZBOT_DB_PATH: $CONTAINER_DATA/gdrive-bot/data.db
    volumes:
      - $DATA_DIR:$CONTAINER_DATA
    depends_on:
      - marzban
    mem_limit: 300m
    logging:
      driver: json-file
      options: {max-size: "10m", max-file: "3"}
EOF
    awk -v blk="$blk" '{print} /^services:[[:space:]]*$/ && !d {while ((getline l < blk) > 0) print l; d=1}' "$COMPOSE_FILE" >"$COMPOSE_FILE.new" && mv "$COMPOSE_FILE.new" "$COMPOSE_FILE"
    rm -f "$blk"; ok "Google Drive bot service added (unified with the panel)"
}

valid_happ_id() { [[ "$1" =~ ^[A-Za-z0-9_-]{4,64}$ ]]; }

old_happ_id() { # Provider ID from an earlier marzban-happ setup / patched share.py (empty when none)
    local id="" f
    f="$HAPP_OLD_CONF/ayar.json"
    [ -f "$f" ] && id="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("provider_id",""))' "$f" 2>/dev/null || true)"
    if [ -z "$id" ] && [ -f "$HAPP_OLD_ROOT/marzban-stable/config.json" ]; then
        id="$(python3 -I -c 'import json,sys; print((json.load(open(sys.argv[1])).get("happ") or {}).get("provider_id",""))' "$HAPP_OLD_ROOT/marzban-stable/config.json" 2>/dev/null || true)"
    fi
    if [ -z "$id" ]; then
        for f in "${EX_DIR:+$EX_DIR/src/app/subscription/share.py}" "$APP_DIR.pre-install-$TS/src/app/subscription/share.py"; do
            [ -n "$f" ] && [ -f "$f" ] || continue
            id="$(grep -m1 -oE '#providerid [A-Za-z0-9_-]+' "$f" 2>/dev/null | awk '{print $2}' || true)"
            [ -n "$id" ] && break
        done
    fi
    if valid_happ_id "$id"; then echo "$id"; fi
    return 0
}

retire_old_happ() { # stop the old timers now (before the new code is copied); files are moved aside after a successful install
    local u sd="${HAPP_SYSTEMCTL:-systemctl}"
    for u in "${HAPP_OLD_TIMERS[@]}"; do
        [ -f "$HAPP_UNIT_DIR/$u" ] || continue
        if command -v "$sd" >/dev/null 2>&1; then "$sd" disable --now "$u" >/dev/null 2>&1 || warn "could not stop the old timer $u (stop it by hand: systemctl disable --now $u)"; fi
        ok "old Happ patch timer switched off: $u"
    done
    return 0
}

archive_old_happ() { # nothing is deleted: the old helper files are moved to one folder
    local dst="$BACKUP_ROOT/old-happ-patch-$TS" p moved=0
    for p in "$HAPP_OLD_SELF" "$HAPP_OLD_CONF" "$HAPP_OLD_STATE" "$HAPP_OLD_ROOT/marzban-stable" \
             "$HAPP_UNIT_DIR"/marzban-happ.{service,timer} "$HAPP_UNIT_DIR"/marzban-yama-bekci.{service,timer} "$HAPP_UNIT_DIR"/marzban-service.{service,timer}; do
        [ -e "$p" ] || continue
        mkdir -p "$dst"; chmod 700 "$dst"
        # the destination name is the full original path ("/etc/marzban-happ" and "/usr/local/sbin/marzban-happ" must not collide)
        local name="${p#/}"; name="${name//\//__}"
        if mv "$p" "$dst/$name"; then moved=1; else warn "could not move $p (left in place)"; fi
    done
    if [ "$moved" -eq 1 ]; then
        if command -v "${HAPP_SYSTEMCTL:-systemctl}" >/dev/null 2>&1; then "${HAPP_SYSTEMCTL:-systemctl}" daemon-reload >/dev/null 2>&1 || true; fi
        HAPP_ARCHIVE="$dst"; ok "old Happ patch files were moved (not deleted) to $dst"
    fi
    return 0
}

setup_happ() { # asks for the Provider ID and writes HAPP_PROVIDER_ID to .env
    [ "$NO_HAPP" -eq 1 ] && return 0
    local cur def id="$HAPP_ID" tries=0
    cur="$(env_get "$ENV_FILE" HAPP_PROVIDER_ID 2>/dev/null || true)"
    def="${cur:-$(old_happ_id)}"
    if [ -z "$id" ]; then
        if interactive; then
            echo "    Happ: the Provider ID is put in front of every subscription (#providerid ...)."
            while [ "$tries" -lt 3 ]; do
                id="$(ask "    Happ Provider ID${def:+ [$def]} (empty = skip, set it later with: marzban happ id NEW_ID): " "$def")"
                id="$(tr -d ' \r\n' <<<"$id")"
                if [ -z "$id" ] || valid_happ_id "$id"; then break; fi
                warn "invalid Provider ID (4-64 characters: letters, digits, - and _)"; id=""; tries=$((tries + 1))
            done
        else
            id="$def"
        fi
    fi
    if [ -z "$id" ]; then ok "Happ: no Provider ID given - Happ lines stay off (set later: marzban happ id NEW_ID)"; return 0; fi
    valid_happ_id "$id" || { warn "Happ: '$id' is not a valid Provider ID; skipped (set it later: marzban happ id NEW_ID)"; return 0; }
    env_set "$ENV_FILE" HAPP_PROVIDER_ID "\"$id\""
    HAPP_ID="$id"; ok "Happ Provider ID: $id"
}

# ---------------------------------------------------------------- Hysteria 2 pre-fill
udp_port_busy() { local l; command -v ss >/dev/null 2>&1 || return 1; l="$(ss -lunH 2>/dev/null | awk '{print $4}' || true)"; grep -Eq "[:.]$1\$" <<<"$l"; }

detect_host_ip() { # public IPv4 of this server, found from the HOST (several services in turn, then the default-route address)
    local ip u
    [ -n "${H2_PUBLIC_IP:-}" ] && { echo "$H2_PUBLIC_IP"; return 0; }
    for u in https://api.ipify.org https://ipv4.icanhazip.com https://ifconfig.me/ip https://checkip.amazonaws.com https://ipv4.ident.me https://ipinfo.io/ip; do
        ip="$(curl -4 -fsS -m 5 "$u" 2>/dev/null | tr -d '[:space:]' || true)"
        if [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] && ! [[ "$ip" =~ ^(10\.|127\.|192\.168\.|169\.254\.|172\.(1[6-9]|2[0-9]|3[01])\.) ]]; then echo "$ip"; return 0; fi
    done
    ip="$(ip -4 -o route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n1)"
    if [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] && ! [[ "$ip" =~ ^(10\.|127\.|192\.168\.|169\.254\.|172\.(1[6-9]|2[0-9]|3[01])\.) ]]; then echo "$ip"; return 0; fi
    return 1
}

h2_run() { # args passed to the bootstrap helper inside the image; result file is $DATA_DIR/.h2-bootstrap.json
    rm -f "$DATA_DIR/.h2-bootstrap.json"
    local envs=(); [ -n "${H2_HOST_IP:-}" ] && envs=(-e "HYSTERIA2_PUBLIC_IP=$H2_HOST_IP")
    $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" run --rm --no-deps -T ${envs[@]+"${envs[@]}"} marzban python -m app.hysteria2.bootstrap "$@" --out "$CONTAINER_DATA/.h2-bootstrap.json" </dev/null >"$WORK/h2.log" 2>&1 || true
    # the temp dir is removed when the installer exits: keep the log of a failed step where the operator can read it
    if [ ! -s "$DATA_DIR/.h2-bootstrap.json" ]; then mkdir -p "$APP_DIR" && cp -f "$WORK/h2.log" "$APP_DIR/install-hysteria.log" 2>/dev/null || true; fi
}

ask_h2() { if [ "$ASK_H2" -eq 1 ]; then ask "$@"; else echo "${2:-}"; fi; }
next_free_udp() { local p="$1"; while udp_port_busy "$p" && [ "$p" -lt 65535 ]; do p=$((p+1)); done; echo "$p"; }

setup_hysteria_quick() { # Blitz-style: SNI (+ port); everything else is generated
    local sni="${H2_SNI:-}" port="${H2_PORT:-}" pubip="${H2_PUBLIC_IP:-}" obfs_args=() tries=0
    c 0 "    Quick setup: only an SNI is needed (the site name clients present, e.g. bts.com or www.google.com)."
    [ -n "$sni" ] || sni="$(ask_h2 "    Enter the SNI [bts.com]: " "bts.com")"
    [ -n "$sni" ] || sni="bts.com"
    if [ -z "$port" ]; then
        c 0 "    Hysteria 2 uses UDP only (QUIC). Open this port for UDP in your firewall/provider panel."
        port="$(ask_h2 "    UDP port for Hysteria 2 [8443]: " 8443)"
    fi
    while :; do
        [[ "$port" =~ ^[0-9]+$ ]] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || { port="$(ask "    Enter a valid port [8443]: " 8443)"; continue; }
        if udp_port_busy "$port"; then
            warn "UDP port $port is already in use on this host."
            if [ "$ASK_H2" -eq 1 ] && interactive; then port="$(ask "    Another UDP port: " "")"; continue; fi
            if [ -n "${H2_PORT:-}" ]; then die "UDP port $port busy; choose another with --hysteria-port"; fi
            port="$(next_free_udp "$port")"; info "using UDP port $port instead"; continue
        fi
        break
    done
    [ "$H2_NO_OBFS" -eq 1 ] && obfs_args=(--no-obfs)
    if [ -z "$pubip" ]; then pubip="$(detect_host_ip || true)"; [ -n "$pubip" ] && info "public IPv4 of this server: $pubip"; fi
    H2_HOST_IP="$pubip"
    local status="failed" attempt=0
    while :; do
        local ip_args=(); [ -n "$pubip" ] && ip_args=(--public-ip "$pubip")
        info "Creating the Hysteria 2 configuration (certificate, pin, port check) ..."
        h2_run quick --data-dir "$CONTAINER_DATA" --sni "$sni" --port "$port" ${ip_args[@]+"${ip_args[@]}"} ${obfs_args[@]+"${obfs_args[@]}"}
        status="$(jq -r '.status // "failed"' "$DATA_DIR/.h2-bootstrap.json" 2>/dev/null || echo failed)"
        if [ "$status" = need_public_ip ] && interactive && [ "$tries" -lt 2 ]; then
            pubip="$(ask "    Could not detect this server's public IPv4. Enter it: " "")"; H2_HOST_IP="$pubip"; tries=$((tries+1)); continue
        fi
        # a transient failure (image still settling, Docker busy): try once more before giving up
        if [ "$status" = failed ] && [ "$attempt" -lt 1 ]; then attempt=$((attempt+1)); sleep 3; continue; fi
        break
    done
    case "$status" in
        configured)
            H2_DONE="$(jq -r '"\(.host):\(.port)"' "$DATA_DIR/.h2-bootstrap.json")"
            ok "Hysteria 2 configured (quick mode): $H2_DONE  SNI=$sni  obfs=$(jq -r '.obfs' "$DATA_DIR/.h2-bootstrap.json")  certificate: self-signed + pin"
            ok "Users get their hysteria2:// link in the dashboard (user -> Hysteria 2 card). Open UDP port $port."
            ;;
        kept) ok "Hysteria 2 settings already present in the restored database - left unchanged" ;;
        *) warn "Hysteria 2 quick setup did not complete: $(jq -r '.message // .status' "$DATA_DIR/.h2-bootstrap.json" 2>/dev/null)"
           mkdir -p "$APP_DIR"; cp -f "$WORK/h2.log" "$APP_DIR/install-hysteria.log" 2>/dev/null || true
           warn "It can be redone any time: dashboard -> Hysteria 2 -> Quick setup   (log: $APP_DIR/install-hysteria.log)"
           tail -n 8 "$WORK/h2.log" 2>/dev/null | sed 's/^/        /' ;;
    esac
    rm -f "$DATA_DIR/.h2-bootstrap.json"
}

setup_hysteria() {
    [ "$NO_H2" -eq 1 ] && { info "Skipping Hysteria 2 pre-fill (--no-hysteria-setup)"; return 0; }
    info "Preparing Hysteria 2"
    local legacy_args=() legacy_port="" use_legacy=0
    # ---- an existing standalone Hysteria 2 (hysteria2_config.yaml) in the restored data
    h2_run legacy --data-dir "$CONTAINER_DATA"
    if [ "$(jq -r '.found // false' "$DATA_DIR/.h2-bootstrap.json" 2>/dev/null)" = true ]; then
        info "Existing Hysteria 2 configuration found in your backup:"
        jq -r '"      file: \(.file)   port: \(.port // "?")/udp   auth: \(.auth_type // "?")   tls: \(.tls)   obfs: \(.obfs // "none")   masquerade: \(.masquerade // "none")   users in file: \((.users|length))"' "$DATA_DIR/.h2-bootstrap.json"
        legacy_port="$(jq -r '.port // empty' "$DATA_DIR/.h2-bootstrap.json")"
        if { [ "$ASK_H2" -eq 0 ] || yesno "    Import these settings (port, obfuscation, masquerade, bandwidth) and keep the old users' passwords? (Y/n) " Y; }; then use_legacy=1; else legacy_args+=(--no-legacy); fi
    fi
    h2_run scan --data-dir "$CONTAINER_DATA"
    local n; n="$(jq 'length' "$DATA_DIR/.h2-bootstrap.json" 2>/dev/null || echo 0)"
    local domain="$H2_DOMAIN" pick
    if [ "$use_legacy" -eq 0 ] && [ -z "$domain" ]; then
        # default = quick (Blitz style); a domain + certificate from the backup is the alternative
        pick=1
        if [ "$ASK_H2" -eq 1 ] && [ -z "$H2_SNI" ] && interactive; then
            c 0 "    Hysteria 2 setup:"
            echo "      1) Quick (recommended): only an SNI is asked; certificate, pin, obfuscation, IP are automatic"
            [ "${n:-0}" -gt 0 ] && echo "      2) Use a domain + certificate found in your Marzban data"
            echo "      0) Skip - configure later in the dashboard"
            pick="$(ask "    Choose [1]: " 1)"; [[ "$pick" =~ ^[0-9]+$ ]] || pick=1
            { [ "$pick" -eq 2 ] && [ "${n:-0}" -eq 0 ]; } && pick=1
        fi
        case "$pick" in
            0) ok "Skipped. Configure Hysteria 2 in the dashboard (Hysteria 2 menu -> Quick setup)."; rm -f "$DATA_DIR/.h2-bootstrap.json"; return 0 ;;
            1) rm -f "$DATA_DIR/.h2-bootstrap.json"; setup_hysteria_quick; return 0 ;;
        esac
    fi
    if [ "${n:-0}" -eq 0 ] && [ "$use_legacy" -eq 0 ]; then
        ok "No usable certificate/domain found: Hysteria 2 stays disabled until you configure it in the dashboard (Hysteria 2 menu)."
        rm -f "$DATA_DIR/.h2-bootstrap.json"; return 0
    fi
    if [ "${n:-0}" -gt 0 ]; then
        info "Domains with a valid certificate found in your Marzban data:"
        jq -r 'to_entries[] | "      \(.key+1)) \(.value.domain)   [\(.value.days_left) days left, \(.value.issuer)\(if .value.self_signed then ", SELF-SIGNED" else "" end)\(if (.value.used_by|length)>0 then ", used by: "+(.value.used_by|join("/")) else "" end)]"' "$DATA_DIR/.h2-bootstrap.json"
        if [ -z "$domain" ]; then
            pick="$(ask_h2 "    Use which domain for Hysteria 2? [1 = recommended, 0 = configure later in the dashboard]: " 1)"
            [[ "$pick" =~ ^[0-9]+$ ]] || pick=1
            [ "$pick" -eq 0 ] && { ok "Skipped. Configure Hysteria 2 in the dashboard."; return 0; }
            domain="$(jq -r --argjson i "$((pick-1))" '.[$i].domain // empty' "$DATA_DIR/.h2-bootstrap.json")"
            [ -n "$domain" ] || { warn "invalid choice; skipping Hysteria 2 pre-fill"; return 0; }
        fi
    fi
    local port="${H2_PORT:-}"
    if [ -z "$port" ]; then
        c 0 "    Hysteria 2 uses UDP only (QUIC). Open this port for UDP in your firewall/provider panel."
        port="$(ask_h2 "    UDP port for Hysteria 2 [${legacy_port:-8443}]: " "${legacy_port:-8443}")"
    fi
    while :; do
        [[ "$port" =~ ^[0-9]+$ ]] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || { port="$(ask "    Enter a valid port [8443]: " 8443)"; continue; }
        if udp_port_busy "$port"; then
            warn "UDP port $port is already in use on this host."
            if [ "$ASK_H2" -eq 1 ] && interactive; then port="$(ask "    Another UDP port: " "")"; continue; fi
            if [ -n "${H2_PORT:-}" ]; then die "UDP port $port busy; choose another with --hysteria-port"; fi
            port="$(next_free_udp "$port")"; info "using UDP port $port instead"; continue
        fi
        break
    done
    local dom_args=() ob_args=(); [ -n "$domain" ] && dom_args=(--domain "$domain")
    if [ "$use_legacy" -eq 0 ] && [ "$H2_NO_OBFS" -eq 0 ]; then
        { [ "$ASK_H2" -eq 0 ] || yesno "    Enable Salamander obfuscation (recommended where plain QUIC is filtered)? (Y/n) " Y; } && ob_args=(--obfs)
    fi
    h2_run apply --data-dir "$CONTAINER_DATA" --port "$port" "${dom_args[@]}" "${ob_args[@]}" "${legacy_args[@]}"
    local status; status="$(jq -r '.status // "failed"' "$DATA_DIR/.h2-bootstrap.json" 2>/dev/null || echo failed)"
    case "$status" in
        configured)
            H2_DONE="$(jq -r '"\(.domain):\(.port)"' "$DATA_DIR/.h2-bootstrap.json")"
            ok "Hysteria 2 configured: $H2_DONE (certificate from your backup)"
            if [ "$(jq -r '.users.imported // [] | length' "$DATA_DIR/.h2-bootstrap.json")" != 0 ] || [ -n "$(jq -r '.users.note // empty' "$DATA_DIR/.h2-bootstrap.json")" ]; then
                jq -r '.users | "    old users: \(.imported|length) imported (password kept), \(.already_had|length) already had Hysteria 2, \(.not_in_marzban|length) not found in Marzban, \(.invalid_password|length) with unusable password"' "$DATA_DIR/.h2-bootstrap.json"
                jq -r '.users.note // empty' "$DATA_DIR/.h2-bootstrap.json" | sed 's/^/    NOTE: /'
                jq '.users' "$DATA_DIR/.h2-bootstrap.json" >"$DATA_DIR/hysteria2-import-report.json" 2>/dev/null || true
                ok "details (names only): $DATA_DIR/hysteria2-import-report.json"
            fi
            jq -r '.legacy.warnings // [] | .[]' "$DATA_DIR/.h2-bootstrap.json" | sed 's/^/    NOTE: /'
            ;;
        kept) ok "Hysteria 2 settings already present in the restored database - left unchanged" ;;
        port_busy) warn "UDP port busy; configure Hysteria 2 in the dashboard" ;;
        rejected|bad_certificate|no_certificate) warn "Hysteria 2 stored as DISABLED: $(jq -r '.message // (.errors|join("; "))' "$DATA_DIR/.h2-bootstrap.json")" ;;
        *) warn "Hysteria 2 pre-fill did not complete (log: $WORK/h2.log):"; tail -n 8 "$WORK/h2.log" | sed 's/^/        /' ;;
    esac
    rm -f "$DATA_DIR/.h2-bootstrap.json"
}
H2_DONE=""; H2_HOST_IP=""

ensure_build_memory() { # building the dashboard needs ~1.2 GB: on a small VPS add a swap file instead of being OOM-killed halfway
    local meminfo="${MEMINFO:-/proc/meminfo}" swapfile="${SWAPFILE:-/swapfile-marzban}" have_mb need_mb free_mb
    have_mb="$(awk '/^(MemTotal|SwapTotal):/ {s+=$2} END {print int(s/1024)}' "$meminfo" 2>/dev/null || echo 0)"
    [ "${have_mb:-0}" -gt 0 ] && [ "$have_mb" -lt 2800 ] || return 0
    need_mb=$((3072 - have_mb)); [ "$need_mb" -ge 512 ] || need_mb=512
    free_mb="$(df -Pm "$(dirname "$swapfile")" 2>/dev/null | awk 'NR==2 {print $4}')"
    if [ -e "$swapfile" ] || [ "${free_mb:-0}" -lt $((need_mb + 3072)) ]; then
        echo "WARNING: little memory (${have_mb} MB) and no room for a swap file; the image build may fail" >&2; return 0
    fi
    if { fallocate -l "${need_mb}M" "$swapfile" 2>/dev/null || dd if=/dev/zero of="$swapfile" bs=1M count="$need_mb" status=none; } \
        && chmod 600 "$swapfile" && mkswap "$swapfile" >/dev/null 2>&1 && swapon "$swapfile" 2>/dev/null; then
        grep -q "^$swapfile " "${FSTAB:-/etc/fstab}" 2>/dev/null || echo "$swapfile none swap sw 0 0" >>"${FSTAB:-/etc/fstab}"
        echo "    added ${need_mb} MB swap ($swapfile) because this server has only ${have_mb} MB memory"
    else
        rm -f "$swapfile"; echo "WARNING: could not enable swap (container-type VPS?); the image build may fail" >&2
    fi
    return 0
}

# ---------------------------------------------------------------- main
need_space() { # two backups + the data moved aside + the image: refuse early instead of filling the disk halfway
    [ "${SKIP_DEPS:-0}" = 1 ] && return 0
    local data free need
    data="$(du -sm --exclude=mysql "$EX_DATA" 2>/dev/null | cut -f1)"; free="$(df -Pm "$(dirname "$DATA_DIR")" | awk 'NR==2 {print $4}')"
    need=$(( ${data:-0} * 3 + 1500 ))
    [ "${free:-$need}" -ge "$need" ] || die "not enough disk space: ${free} MB free, about ${need} MB needed. Nothing was changed."
}
rehearse_upgrade() { # the new version migrates a COPY of the database first; the old panel is still running
    [ -f "$WORK/exbk/db_backup.sqlite" ] || return 0
    local rd="$WORK/rehearsal" out; mkdir -p "$rd"; cp "$WORK/exbk/db_backup.sqlite" "$rd/db.sqlite3"
    info "Rehearsing the upgrade on a copy of your database"
    out="$(docker run --rm --network none --entrypoint bash -e SQLALCHEMY_DATABASE_URL="sqlite:////rehearse/db.sqlite3" -v "$rd:/rehearse" "$IMAGE_TAG" \
        -c 'cd /code && alembic upgrade head' 2>&1 </dev/null)" || { tail -n 8 <<<"$out" >&2; die "the upgrade failed on a copy of your database - the old Marzban was NOT touched (backup: $AUTO_BACKUP_FILE)"; }
    out="$(python3 -I "$SRC/scripts/verify_data.py" "$WORK/exbk/db_backup.sqlite" "$rd/db.sqlite3")" \
        || { echo "$out" >&2; die "the upgrade would lose data - the old Marzban was NOT touched (backup: $AUTO_BACKUP_FILE)"; }
    ok "rehearsal passed, $out"
}
check_nothing_lost() { # users, connection keys, subscription links and Google Drive links: all of them, or the old panel comes back
    local new=- old=- out url; [ "$DB_TYPE" = sqlite ] && [ "$BK_DB_KIND" = sqlite ] && {
        url="$(env_get "$ENV_FILE" SQLALCHEMY_DATABASE_URL)"; old="$BK_DB_FILE"; new="$DATA_DIR/${url#sqlite:////var/lib/marzban/}"; }
    local bot="$BK/marzban_data/gdrive-bot/data.db"; { [ -f "$bot" ] && sqlite_ok "$bot" subscriptions; } || bot=-
    if out="$(verify_data "$old" "$new" "$bot" "$DATA_DIR/gdrive-bot/data.db")"; then ok "checked $1 - $out"
    else echo "$out" >&2; die "something is missing $1 (compared with the backup $bf)"; fi
}

main() {
    parse_args "$@"
    check_root
    WORK="$(mktemp -d /tmp/marzban-h2-install.XXXXXX)"
    resolve_source
    [ "${SKIP_DEPS:-0}" = 1 ] && { command -v docker >/dev/null 2>&1 || die "docker not found"; docker compose version >/dev/null 2>&1 && COMPOSE="docker compose" || COMPOSE="docker-compose"; } || ensure_dependencies
    umask 077   # from here on .env, backups and databases are written; files that others must read get their mode explicitly

    IMAGE_TAG="marzban-hysteria2:$(src_version)"
    info "Marzban 0.8.4 + Hysteria 2 installer (edition $(src_version)) - by xd (@yone_xd) & bugbusta (@art_servers)"
    check_upstream_version
    local restore=0 bf="" existing=0
    AUTO_BACKUP_FILE=""

    # ---- an already installed Marzban: back it up first, then install over it
    if [ "$NO_EXISTING" -eq 0 ] && detect_existing; then
        existing=1
        existing_summary
        ok "Existing Marzban detected - it will be backed up automatically and upgraded in place (users, database and certificates are kept)"
        if [ -f "$EX_DATA/db.sqlite3" ]; then
            local why; why="$(check_db_compat "$EX_DATA/db.sqlite3")" || die "$why. This edition is built on Marzban 0.8.4, so installing it over a newer database would be a downgrade. Nothing was changed."
        fi
        mkdir -p "$BACKUP_ROOT"; exec 8>"$BACKUP_ROOT/.install.lock"
        if command -v flock >/dev/null 2>&1; then flock -n 8 || die "another installation is already running on this server"; fi
        need_space
        auto_backup_existing
        # build the new image BEFORE touching the running panel: a blocked registry or a build error must not leave it down
        if [ "${SKIP_DEPS:-0}" != 1 ] || [ -n "${FORCE_PREBUILD:-}" ]; then
            ensure_build_memory
            info "Building the new image first (the old panel keeps running meanwhile)"
            if docker image inspect "$IMAGE_TAG" >/dev/null 2>&1; then RB_IMAGE="marzban-hysteria2:before-$TS"; docker tag "$IMAGE_TAG" "$RB_IMAGE" || RB_IMAGE=""; fi
            ${LOW_PRIO[@]+"${LOW_PRIO[@]}"} docker build -t "$IMAGE_TAG" "$SRC" </dev/null || die "the image build failed - the old Marzban was NOT touched (backup: $AUTO_BACKUP_FILE)"
            rehearse_upgrade
        fi
        # the stack is only stopped after the backup exists and passed its checks
        bf="$AUTO_BACKUP_FILE"
        [ -n "$BACKUP_ARG" ] && { bf="$(find_backup_file "$BACKUP_ARG")" || die "Backup not found: $BACKUP_ARG (nothing was changed)"; }
        validate_archive "$bf" || die "Backup rejected: $bf (the old Marzban was NOT touched)"
        trap '' HUP          # a dropped SSH connection must not interrupt the switch-over halfway
        info "Stopping the old Marzban stack (volumes are never removed)"
        local ecf="${EX_DIR:+$EX_DIR/docker-compose.yml}"
        OLD_STACK_STOPPED=1; OLD_STACK_HINT="cd ${EX_DIR:-$APP_DIR} && docker compose up -d   (compose files copy: $APP_DIR.pre-install-$TS)"
        if [ -n "$ecf" ] && [ -f "$ecf" ]; then
            mkdir -p "$APP_DIR.pre-install-$TS"; cp -a "$EX_DIR/.env" "$ecf" "$APP_DIR.pre-install-$TS/" 2>/dev/null || true
            # the image build took minutes and the old panel went on working: users and links added meanwhile must come along.
            # Stop what writes (not the database service), then take the backup that is really restored.
            local s; for s in gdrive-bot marzban; do grep -q "^  $s:" "$ecf" && ( cd "$EX_DIR" && $COMPOSE -f "$ecf" $([ "$EX_DIR" = "$APP_DIR" ] && echo "-p $APP_NAME") stop "$s" >/dev/null 2>&1 ) || true; done
            [ -n "$BACKUP_ARG" ] || { info "Taking the final backup (nothing writes any more)"; auto_backup_existing; }
            if [ "$EX_DIR" = "$APP_DIR" ]; then $COMPOSE -f "$ecf" -p "$APP_NAME" down >/dev/null 2>&1 || true
            else ( cd "$EX_DIR" && $COMPOSE -f "$ecf" down >/dev/null 2>&1 ) || true; fi
        fi
        docker ps -a --format '{{.Names}} {{.Image}}' 2>/dev/null | awk '{ split($2, a, ":"); if (tolower(a[1]) ~ /(^|\/)marzban(-hysteria2)?$/) print $1 }' | while read -r n; do
            # another Marzban on the same server (its own compose folder) is not ours to remove
            local wd; wd="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' "$n" 2>/dev/null || true)"
            if [ -n "$wd" ] && [ -n "$EX_DIR" ] && [ "$wd" != "$EX_DIR" ] && [ "$wd" != "$APP_DIR" ]; then warn "leaving container $n alone (it belongs to $wd)"; continue; fi
            docker rm -f "$n" >/dev/null 2>&1 || true
        done
        if [ -n "$EX_DIR" ] && [ "$EX_DIR" != "$APP_DIR" ] && [ -d "$EX_DIR" ]; then
            mkdir -p "$BACKUP_ROOT/old-marzban-dir-$TS"; mv "$EX_DIR" "$BACKUP_ROOT/old-marzban-dir-$TS/" && EX_MOVED="$BACKUP_ROOT/old-marzban-dir-$TS/$(basename "$EX_DIR")" && ok "old install directory moved to $BACKUP_ROOT/old-marzban-dir-$TS"
        fi
        if [ -d "$APP_DIR/src" ]; then 
            local same=0; [ "$SRC" -ef "$APP_DIR/src" ] && same=1      # `cd /opt/marzban/src && bash install.sh`
            mkdir -p "$APP_DIR.pre-install-$TS"
            mv "$APP_DIR/src" "$APP_DIR.pre-install-$TS/src" && [ "$same" = 1 ] && { SRC="$APP_DIR.pre-install-$TS/src"; cd "$SRC"; }
        fi
        restore=1
    fi

    # ---- the backup question (only when no existing install already provided one)
    if [ "$restore" -eq 0 ]; then
    if [ -n "$BACKUP_ARG" ]; then
        bf="$(find_backup_file "$BACKUP_ARG")" || die "Backup not found: $BACKUP_ARG"
        validate_archive "$bf" || die "Backup rejected: $bf"; restore=1
    elif [ "$NO_BACKUP" -eq 0 ]; then
        # nothing installed: look for backup archives by ourselves and only ask when one is really there
        local found=""; found="$(scan_backups)"
        if [ -n "$found" ] && interactive; then
            local newest; newest="$(head -n1 <<<"$found")"
            c 0 "    Marzban backup archive(s) found on this server:"; sed 's/^/      /' <<<"$found" | head -n 5
            if yesno "    Restore the newest one ($newest)? (Y/n) " Y; then
                if bf="$(find_backup_file "$newest")" && validate_archive "$bf"; then restore=1; else warn "could not use it; installing fresh"; fi
            fi
        elif [ -n "$found" ]; then
            info "backup archives exist but this run is non-interactive; installing fresh (use --backup PATH to restore one)"
        fi
    fi
    fi

    disable_ipv6      # only now: every check that can stop the installation has passed
    cleanup_old_hysteria
    [ "$NO_HAPP" -eq 1 ] || retire_old_happ

    copy_source
    mkdir -p "$APP_DIR" "$DATA_DIR"
    if [ "$restore" -eq 1 ]; then
        info "Restoring from $bf"
        extract_backup "$bf"
        restore_files
    else
        info "Fresh installation ($DB_TYPE)"
        render_compose_fresh "$DB_TYPE"; fresh_env; h2_env
    fi
    patch_compose_limits
    [ "$restore" -eq 1 ] && check_nothing_lost "after restoring the files"
    setup_happ
    setup_google_api
    setup_google_bot
    ok "wrote $COMPOSE_FILE and $ENV_FILE"
    mkdir -p "$BIN_DIR"; install -m 755 "$APP_DIR/src/scripts/marzban.sh" "$BIN_DIR/marzban"; ok "installed $BIN_DIR/marzban"
    install_helpers

    [ "$NO_START" -eq 1 ] && { info "--no-start: stopping here. Start with: marzban up"; return 0; }

    import_sql_dump
    [ "${SKIP_DEPS:-0}" = 1 ] || ensure_build_memory
    info "Building the Marzban + Hysteria 2 image (first build takes a few minutes)"
    $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" build
    if [ "$DB_TYPE" != sqlite ] && [ "$BK_DB_KIND" != sql ]; then $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" up -d "$DB_TYPE"; sleep 15; fi
    # settings are pre-filled on restores (certificates exist) and offered on fresh installs only when certificates are present
    setup_hysteria
    info "Starting Marzban"
    $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" up -d --remove-orphans --force-recreate

    local port; port="$(env_get "$ENV_FILE" UVICORN_PORT)"; port="${port:-8000}"
    info "Waiting for the panel"
    if wait_panel "${PANEL_WAIT:-180}"; then echo; c 32 "Marzban is up (panel port $port)."
    elif [ "$existing" -eq 1 ]; then
        $COMPOSE -f "$COMPOSE_FILE" -p "$APP_NAME" logs --tail 60 marzban >"$BACKUP_ROOT/failed-start-$TS.log" 2>&1 || true
        die "the new panel did not start (its log: $BACKUP_ROOT/failed-start-$TS.log)"
    else echo; warn "The panel did not answer on port $port yet. Check: marzban logs"; fi
    [ "$restore" -eq 1 ] && check_nothing_lost "in the running panel"
    OLD_STACK_STOPPED=0          # from here on the new installation is the good one
    [ -n "$RB_IMAGE" ] && docker rmi "$RB_IMAGE" >/dev/null 2>&1 || true
    [ "$NO_HAPP" -eq 1 ] || archive_old_happ
    [ -n "$H2_DONE" ] && c 32 "Hysteria 2: $H2_DONE (UDP). Open the UDP port in your firewall."
    if [ -n "$HAPP_ID" ]; then echo "Happ:                     Provider ID $HAPP_ID   (change: marzban happ id NEW_ID  |  panel -> Groups -> Branding -> Happ)"
    else echo "Happ:                     no Provider ID yet (marzban happ id NEW_ID)"; fi
    [ "$restore" -eq 0 ] && { echo; echo "Create the first admin:   marzban cli admin create --sudo"; }
    echo "Hysteria 2 settings:      dashboard -> menu -> Hysteria 2"
    [ -n "$AUTO_BACKUP_FILE" ] && echo "Backup of the old install: $AUTO_BACKUP_FILE"
    echo "Updates:                  panel -> menu -> System -> Updates (GitHub repo field)   or: marzban-update check|apply|rollback"
    echo "Health / tuning:          marzban doctor     |  marzban tune <low|medium|full|auto>  |  marzban-diagnose"
    echo "Commands:                 marzban up|down|restart|logs|status|update|backup|doctor|tune|happ|cli"
    echo "Docs:                     $APP_DIR/src/README-HYSTERIA2.md"
}

main "$@"
