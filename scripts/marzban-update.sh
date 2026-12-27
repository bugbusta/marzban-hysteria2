#!/usr/bin/env bash
# marzban-update: GitHub based, user-data-safe updater for the Marzban + Hysteria 2 edition.
#
#   marzban-update check [--quiet]       is there a newer version?  (exit 0 = up to date, 10 = update available, 3 = cannot reach GitHub)
#   marzban-update apply [--force]       update now (backup -> build in the background -> migration rehearsal -> swap -> health check -> auto rollback)
#   marzban-update auto                  what the daily timer runs: check, and apply when UPDATE_AUTO=on
#   marzban-update rollback [--with-database]  back to the version before the last update (data is only replaced with the flag)
#   marzban-update status                show the last state
#   marzban-update set-repo OWNER/NAME [--branch main] [--channel release|branch] [--auto on|off] [--proxy URL] [--token TOKEN]
#   marzban-update config                show the settings
#   marzban-update handle-request        run what the panel asked for (check|apply), used by the systemd path unit
#   marzban-update install-timer | remove-timer
#   marzban-update backups               list the pre-update backups
#
# What is guaranteed (and what is not) is written down in README-HYSTERIA2.md, section "Updates".
# The panel keeps serving while the new image is downloaded, built and rehearsed on a COPY of the database; the only
# interruption is the container swap at the very end (seconds). Users, subscriptions and the database are never touched
# by a failed update. Environment overrides (used by the tests): APP_DIR DATA_DIR UPDATE_API_BASE UPDATE_ALLOW_HTTP.
set -uo pipefail

APP_NAME="${APP_NAME:-marzban}"
INSTALL_DIR="${INSTALL_DIR:-/opt}"
APP_DIR="${APP_DIR:-$INSTALL_DIR/$APP_NAME}"
DATA_DIR="${DATA_DIR:-/var/lib/$APP_NAME}"
CONTAINER_DATA="/var/lib/marzban"
COMPOSE_FILE="$APP_DIR/docker-compose.yml"
ENV_FILE="$APP_DIR/.env"
CONF="$APP_DIR/update.conf"
UPD="$DATA_DIR/update"                 # visible to the panel container (state.json, request, update.log)
WORK="$APP_DIR/.update"                # private: lock, staging
BACKUPS="$APP_DIR/update-backups"
STATE="$UPD/state.json"
LOG="$UPD/update.log"
SERVICE="${UPDATE_SERVICE:-marzban}"
LANG_UI="${UPDATE_LANG:-tr}"
ERR="$(mktemp)"; trap 'rm -f "$ERR"' EXIT
BIN_DIR="${BIN_DIR:-/usr/local/bin}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"

# ------------------------------------------------------------------ messages
say() { # say key [args]   user-facing one-liners, Turkish by default (UPDATE_LANG=en for English)
    local k="$1"; shift
    case "$LANG_UI:$k" in
        tr:uptodate)   printf 'Güncelleme yok. Sürüm %s güncel.\n' "$@" ;;
        en:uptodate)   printf 'No update. Version %s is current.\n' "$@" ;;
        tr:available)  printf 'Güncelleme var: %s -> %s\n' "$@" ;;
        en:available)  printf 'Update available: %s -> %s\n' "$@" ;;
        tr:unreach)    printf 'Güncelleme sunucusuna (GitHub) ulaşılamadı: %s\n' "$@" ;;
        en:unreach)    printf 'Cannot reach the update server (GitHub): %s\n' "$@" ;;
        tr:norelease)  printf 'Depoda henüz yayınlanmış sürüm (release) yok; güncelleme yok.\n' ;;
        en:norelease)  printf 'The repository has no published release yet; no update.\n' ;;
        tr:norepo)     printf 'Güncelleme deposu ayarlı değil. Ayarlamak için: marzban-update set-repo KULLANICI/DEPO\n' ;;
        en:norepo)     printf 'No update repository configured. Set it with: marzban-update set-repo OWNER/REPO\n' ;;
        tr:done)       printf 'Güncellendi: %s -> %s. Kullanıcılar ve veritabanı korundu.\n' "$@" ;;
        en:done)       printf 'Updated: %s -> %s. Users and database preserved.\n' "$@" ;;
        tr:failed)     printf 'Güncelleme BAŞARISIZ, önceki sürüm geri yüklendi: %s\n' "$@" ;;
        en:failed)     printf 'Update FAILED, previous version restored: %s\n' "$@" ;;
        tr:aborted)    printf 'Güncelleme başlamadan durduruldu (hiçbir şey değişmedi): %s\n' "$@" ;;
        en:aborted)    printf 'Update stopped before changing anything: %s\n' "$@" ;;
        tr:busy)       printf 'Başka bir güncelleme sürüyor.\n' ;;
        en:busy)       printf 'Another update is running.\n' ;;
    esac
}

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
# the panel container can write into $UPD: never follow a link it may have put there (this script runs as root)
no_links() { local f; for f in "$LOG" "$STATE" "$STATE.tmp"; do [ -L "$f" ] && rm -f "$f"; done; return 0; }
log() { mkdir -p "$UPD" 2>/dev/null; no_links; printf '%s %s\n' "$(now)" "$*" | tee -a "$LOG" >&2; }
die() { log "ERROR: $*"; exit 1; }

# ------------------------------------------------------------------ settings
UPDATE_REPO=""; UPDATE_CHANNEL="release"; UPDATE_BRANCH="main"; UPDATE_AUTO="on"; UPDATE_KEEP=5
UPDATE_PROXY=""; UPDATE_TOKEN=""; UPDATE_PANEL_APPLY="on"
UPDATE_API_BASE="${UPDATE_API_BASE:-https://api.github.com}"
load_conf() {
    [ -f "$CONF" ] || return 0
    local k v
    while IFS='=' read -r k v; do
        case "$k" in
            UPDATE_REPO|UPDATE_CHANNEL|UPDATE_BRANCH|UPDATE_AUTO|UPDATE_KEEP|UPDATE_PROXY|UPDATE_TOKEN|UPDATE_PANEL_APPLY)
                v="${v%\"}"; v="${v#\"}"; printf -v "$k" '%s' "$v" ;;
        esac
    done <"$CONF"   # parsed, never sourced: a damaged file cannot run code
}
save_conf() {
    mkdir -p "$APP_DIR"
    ( umask 077; cat >"$CONF.tmp" <<EOF
UPDATE_REPO=$UPDATE_REPO
UPDATE_CHANNEL=$UPDATE_CHANNEL
UPDATE_BRANCH=$UPDATE_BRANCH
UPDATE_AUTO=$UPDATE_AUTO
UPDATE_KEEP=$UPDATE_KEEP
UPDATE_PROXY=$UPDATE_PROXY
UPDATE_TOKEN=$UPDATE_TOKEN
UPDATE_PANEL_APPLY=$UPDATE_PANEL_APPLY
EOF
    ) && mv "$CONF.tmp" "$CONF"
}

# ------------------------------------------------------------------ state file (read by the panel)
state_set() { # state_set key=value ...   (atomic merge)
    mkdir -p "$UPD" 2>/dev/null; no_links
    python3 - "$STATE" "$@" <<'PY'
import json, os, sys
path, pairs = sys.argv[1], sys.argv[2:]
try:
    d = json.load(open(path))
except Exception:
    d = {}
for p in pairs:
    k, _, v = p.partition("=")
    d[k] = True if v == "true" else False if v == "false" else v
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(d, f, indent=1)
os.replace(tmp, path)
os.chmod(path, 0o644)
PY
}
step() { state_set "status=updating" "step=$1" "message=$2"; log "step: $1 - $2"; }

# ------------------------------------------------------------------ helpers
installed_version() { local v; v="$(tr -d ' \r\n' <"$APP_DIR/src/VERSION" 2>/dev/null)"; echo "${v:-0.0.0}"; }
ver_gt() { [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n1)" = "$1" ]; }

curl_gh() { # curl_gh URL [extra curl args]  -> body on stdout
    local url="$1"; shift
    local args=(-fsSL --max-time 60 --retry 3 --retry-delay 2 -H "User-Agent: marzban-update")
    case " $* " in *"Accept:"*) ;; *) args+=(-H "Accept: application/vnd.github+json") ;; esac
    [ -n "$UPDATE_PROXY" ] && args+=(--proxy "$UPDATE_PROXY")
    [ -n "$UPDATE_TOKEN" ] && args+=(-H "Authorization: Bearer $UPDATE_TOKEN")
    if [ "${UPDATE_ALLOW_HTTP:-0}" = 1 ]; then :; else args+=(--proto '=https' --proto-redir '=https'); fi
    curl "${args[@]}" "$@" "$url"
}

detect_compose() {
    if docker compose version >/dev/null 2>&1; then COMPOSE=(docker compose)
    elif command -v docker-compose >/dev/null 2>&1; then COMPOSE=(docker-compose)
    else return 1; fi
}
dc() { "${COMPOSE[@]}" -f "$COMPOSE_FILE" -p "$APP_NAME" "$@"; }

env_val() { # env_val KEY default
    local v; v="$(grep -E "^[[:space:]]*$1[[:space:]]*=" "$ENV_FILE" 2>/dev/null | tail -n1 | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//; s/^'"'"'//; s/'"'"'[[:space:]]*$//')"
    echo "${v:-$2}"
}
db_url() { env_val SQLALCHEMY_DATABASE_URL "sqlite:///db.sqlite3"; }
db_host_path() { # sqlite file on the host (empty when not sqlite / not on the mounted volume)
    local u; u="$(db_url)"
    case "$u" in
        sqlite:////var/lib/marzban/*) echo "$DATA_DIR/${u#sqlite:////var/lib/marzban/}" ;;
        sqlite:///*) echo "" ;;
        *) echo "" ;;
    esac
}
is_sqlite() { case "$(db_url)" in sqlite:*) return 0 ;; *) return 1 ;; esac; }

COUNT_PY='
import json, sqlite3, sys
con = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=30)
out = {"integrity": con.execute("PRAGMA integrity_check").fetchone()[0], "tables": {}}
for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type=\"table\" AND name NOT LIKE \"sqlite_%\"").fetchall():
    out["tables"][t] = con.execute("SELECT COUNT(*) FROM \"%s\"" % t).fetchone()[0]
print(json.dumps(out))
'
count_json() { python3 -c "$COUNT_PY" "$1"; }
jq_py() { python3 -c "import json,sys; d=json.loads(sys.argv[1]); print($2)" "$1"; }

health_url() { # follows the operator's port, address, TLS and dashboard path
    local port scheme=http host path; port="$(env_val UVICORN_PORT 8000)"
    [ -n "$(env_val UVICORN_SSL_CERTFILE '')" ] && scheme=https
    host="$(env_val UVICORN_HOST 0.0.0.0)"
    case "$host" in ""|0.0.0.0|localhost) host=127.0.0.1 ;; ::) host="[::1]" ;; *:*) host="[$host]" ;; esac
    path="$(env_val DASHBOARD_PATH /dashboard/)"; path="/${path#/}"; path="${path%/}/"
    echo "$scheme://$host:$port$path"
}
healthy() {
    local uds url; uds="$(env_val UVICORN_UDS '')"; url="$(health_url)"
    if [ -n "$uds" ]; then curl -fsk --max-time 5 --unix-socket "${uds/#$CONTAINER_DATA/$DATA_DIR}" -o /dev/null "http://localhost/${url#*://*/}" 2>/dev/null; return; fi
    curl -fsk --max-time 5 -o /dev/null "$url" 2>/dev/null
}
wait_healthy() { # wait_healthy seconds
    local deadline=$((SECONDS + $1))
    while [ $SECONDS -lt $deadline ]; do healthy && return 0; sleep 2; done
    return 1
}
container_id() { dc ps -q "$SERVICE" 2>/dev/null | head -n1; }
restart_count() { local c; c="$(container_id)"; [ -n "$c" ] && docker inspect -f '{{.RestartCount}}' "$c" 2>/dev/null || echo 0; }

# ------------------------------------------------------------------ check
REMOTE_VERSION=""; REMOTE_REF=""; REMOTE_TARBALL=""; REMOTE_SHA_URL=""; REMOTE_COMMIT=""
fetch_remote() { # sets REMOTE_*; returns 0 ok, 3 unreachable, 4 no release
    [ -n "$UPDATE_REPO" ] || return 5
    local json
    if [ "$UPDATE_CHANNEL" = release ]; then
        if ! json="$(curl_gh "$UPDATE_API_BASE/repos/$UPDATE_REPO/releases/latest" 2>"$ERR")"; then
            if grep -q "404" "$ERR" 2>/dev/null; then rm -f "$ERR"; return 4; fi
            REMOTE_ERR="$(tr '\n' ' ' <"$ERR" | cut -c1-200)"; rm -f "$ERR"; return 3
        fi
        rm -f "$ERR"
        local parsed
        parsed="$(python3 - "$json" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
tag = d.get("tag_name", "")
assets = d.get("assets", [])
tgz = next((a["browser_download_url"] for a in assets if a["name"].endswith(".tar.gz")), "")
sha = next((a["browser_download_url"] for a in assets if a["name"].endswith(".tar.gz.sha256") or a["name"].endswith(".sha256")), "")
print(tag); print(tgz or d.get("tarball_url", "")); print(sha)
PY
)" || { REMOTE_ERR="unreadable release data"; return 3; }
        REMOTE_REF="$(sed -n 1p <<<"$parsed")"; REMOTE_TARBALL="$(sed -n 2p <<<"$parsed")"; REMOTE_SHA_URL="$(sed -n 3p <<<"$parsed")"
        REMOTE_VERSION="${REMOTE_REF#v}"
        [[ "$REMOTE_VERSION" =~ ^[0-9]+(\.[0-9]+){1,3}([-+][0-9A-Za-z.]+)?$ ]] || { REMOTE_ERR="release tag '$REMOTE_REF' is not a version"; return 3; }
        [ -n "$REMOTE_TARBALL" ] || { REMOTE_ERR="release has no tarball"; return 3; }
    else
        local sha raw
        sha="$(curl_gh "$UPDATE_API_BASE/repos/$UPDATE_REPO/commits/$UPDATE_BRANCH" -H "Accept: application/vnd.github.sha" 2>"$ERR")" || { REMOTE_ERR="$(tr '\n' ' ' <"$ERR" | cut -c1-200)"; rm -f "$ERR"; return 3; }
        rm -f "$ERR"
        [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { REMOTE_ERR="unexpected commit answer"; return 3; }
        raw="$(curl_gh "$UPDATE_API_BASE/repos/$UPDATE_REPO/contents/VERSION?ref=$UPDATE_BRANCH" -H "Accept: application/vnd.github.raw" 2>/dev/null | tr -d ' \r\n')" || raw=""
        [ -n "$raw" ] || { REMOTE_ERR="no VERSION file on branch $UPDATE_BRANCH"; return 3; }
        REMOTE_VERSION="$raw"; REMOTE_REF="$sha"; REMOTE_COMMIT="$sha"
        REMOTE_TARBALL="$UPDATE_API_BASE/repos/$UPDATE_REPO/tarball/$sha"
    fi
    return 0
}

installed_commit() { cat "$WORK/installed_commit" 2>/dev/null || true; }

update_needed() { # uses REMOTE_*; 0 = yes
    local cur; cur="$(installed_version)"
    if ver_gt "$REMOTE_VERSION" "$cur"; then return 0; fi
    if [ "$UPDATE_CHANNEL" = branch ] && [ "$REMOTE_VERSION" = "$cur" ] && [ -n "$REMOTE_COMMIT" ]; then
        local ic; ic="$(installed_commit)"; [ -n "$ic" ] && [ "$ic" != "$REMOTE_COMMIT" ] && return 0
    fi
    return 1
}

cmd_check() {
    local quiet=0; [ "${1:-}" = "--quiet" ] && quiet=1
    load_conf; mkdir -p "$UPD"
    local cur; cur="$(installed_version)"
    if [ -z "$UPDATE_REPO" ]; then
        state_set "current=$cur" "update_available=false" "configured=false" "checked_at=$(now)" "message=no repository configured"
        [ $quiet = 1 ] || say norepo; return 0
    fi
    REMOTE_ERR=""
    fetch_remote; local rc=$?
    local common=("current=$cur" "repo=$UPDATE_REPO" "channel=$UPDATE_CHANNEL" "branch=$UPDATE_BRANCH" "auto=$([ "$UPDATE_AUTO" = on ] && echo true || echo false)" "configured=true" "checked_at=$(now)")
    case $rc in
        0) ;;
        4) state_set "${common[@]}" "latest=$cur" "update_available=false" "check_error=" "message=no release yet"; [ $quiet = 1 ] || say norelease; return 0 ;;
        *) state_set "${common[@]}" "check_error=${REMOTE_ERR:-unreachable}" "message=update server unreachable"; [ $quiet = 1 ] || say unreach "${REMOTE_ERR:-unreachable}"; return 3 ;;
    esac
    if update_needed; then
        state_set "${common[@]}" "latest=$REMOTE_VERSION" "update_available=true" "check_error=" "message=update available"
        [ $quiet = 1 ] || say available "$cur" "$REMOTE_VERSION"; return 10
    fi
    state_set "${common[@]}" "latest=$REMOTE_VERSION" "update_available=false" "check_error=" "message=up to date"
    [ $quiet = 1 ] || say uptodate "$cur"; return 0
}

# ------------------------------------------------------------------ apply
STAGING=""; PRE_COMPOSE=""; PRE_SRC=""; BK=""; OLD_TAG=""; NEW_TAG=""; ROLLBACK_IMAGE=""; PRE_JSON=""
abort_clean() { # before the swap: nothing changed on the live system
    local why="$1"
    log "ABORT (nothing was changed): $why"
    [ -n "$STAGING" ] && rm -rf "$STAGING"
    state_set "status=idle" "step=" "last_result=aborted" "last_error=$why" "message=aborted before changing anything" "last_run_at=$(now)"
    say aborted "$why" >&2
    exit 1
}

safe_extract() { # safe_extract tarball destdir  (strips the top directory, rejects links/absolute/.. paths)
    python3 - "$1" "$2" <<'PY'
import os, sys, tarfile
tgz, dest = sys.argv[1], os.path.realpath(sys.argv[2])
os.makedirs(dest, exist_ok=True)
with tarfile.open(tgz, "r:gz") as tf:
    members = tf.getmembers()
    tops = {m.name.split("/", 1)[0] for m in members if m.name not in (".", "./")}
    strip = len(tops) == 1 and any("/" in m.name for m in members)
    total = 0
    for m in members:
        name = m.name[2:] if m.name.startswith("./") else m.name
        if strip:
            parts = name.split("/", 1)
            name = parts[1] if len(parts) > 1 else ""
        if not name or name == ".":
            continue
        if name.startswith("/") or ".." in name.split("/"):
            sys.exit(f"unsafe path in archive: {m.name}")
        if m.issym() or m.islnk():
            target = m.linkname
            if os.path.isabs(target) or ".." in target.split("/"):
                sys.exit(f"unsafe link in archive: {m.name} -> {target}")
        if m.isdev() or m.isfifo():
            sys.exit(f"special file in archive: {m.name}")
        total += max(m.size, 0)
        if total > 800 * 1024 * 1024:
            sys.exit("archive is unreasonably large")
        out = os.path.realpath(os.path.join(dest, name))
        if not (out == dest or out.startswith(dest + os.sep)):
            sys.exit(f"path escapes the target: {m.name}")
        m.name = name
        m.uid = m.gid = 0; m.uname = m.gname = ""
        if m.isdir():
            m.mode = 0o755
        elif m.isreg():
            m.mode = 0o755 if m.mode & 0o111 else 0o644
        tf.extract(m, dest, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
PY
}

preflight() {
    [ "$(id -u)" = 0 ] || abort_clean "must run as root"
    command -v docker >/dev/null || abort_clean "docker is not installed"
    detect_compose || abort_clean "docker compose is not available"
    for t in curl tar python3 flock; do command -v "$t" >/dev/null || abort_clean "$t is required"; done
    [ -f "$COMPOSE_FILE" ] && [ -f "$ENV_FILE" ] || abort_clean "$APP_DIR is not a Marzban install (docker-compose.yml/.env missing)"
    [ -d "$APP_DIR/src" ] || abort_clean "$APP_DIR/src is missing"
    if is_sqlite; then
        [ -n "$(db_host_path)" ] || abort_clean "the SQLite database is not on the mounted volume ($(db_url)); refusing to recreate the container"
        [ -f "$(db_host_path)" ] || abort_clean "database file $(db_host_path) not found"
    else
        log "NOTE: non-SQLite database: the update works from a logical dump, the migration rehearsal is skipped"
    fi
    local free_kb; free_kb="$(df -Pk "$APP_DIR" | awk 'NR==2{print $4}')"
    [ "${free_kb:-0}" -gt $((2 * 1024 * 1024)) ] || abort_clean "less than 2 GiB free on $APP_DIR (the image build needs it)"
    local dr; dr="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
    [ -d "$dr" ] || dr=/
    free_kb="$(df -Pk "$dr" 2>/dev/null | awk 'NR==2{print $4}')"
    [ "${free_kb:-0}" -gt $((2 * 1024 * 1024)) ] || abort_clean "less than 2 GiB free on $dr"
}

do_backup() {
    local ts; ts="$(date +%Y%m%d-%H%M%S)"
    BK="$BACKUPS/pre-update-$ts-$(installed_version)"
    ( umask 077; mkdir -p "$BK" ) || abort_clean "cannot create $BK"
    if is_sqlite; then
        python3 - "$(db_host_path)" "$BK/db.sqlite3" <<'PY' || abort_clean "SQLite online backup failed"
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=60)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)   # consistent snapshot while the panel keeps running (WAL aware)
dst.close(); src.close()
PY
        PRE_JSON="$(count_json "$BK/db.sqlite3")" || abort_clean "cannot read the backup"
        [ "$(jq_py "$PRE_JSON" 'd["integrity"]')" = ok ] || abort_clean "the backup failed the integrity check; the live database may be damaged (run marzban doctor)"
        log "backup db ok: $(jq_py "$PRE_JSON" '", ".join("%s=%s" % (k, v) for k, v in d["tables"].items() if k in ("users","admins","proxies"))')"
    else
        local svc; svc="$(grep -Eo '^  (mysql|mariadb):' "$COMPOSE_FILE" | head -n1 | tr -d ' :')"
        [ -n "$svc" ] || abort_clean "cannot find the mysql/mariadb service in docker-compose.yml"
        dc exec -T "$svc" sh -c 'mysqldump --single-transaction --routines --triggers -u root -p"$MYSQL_ROOT_PASSWORD" --databases "${MYSQL_DATABASE:-marzban}" 2>/dev/null || mariadb-dump --single-transaction --routines --triggers -u root -p"$MYSQL_ROOT_PASSWORD" --databases "${MYSQL_DATABASE:-marzban}"' >"$BK/db.sql" \
            || abort_clean "database dump failed"
        [ -s "$BK/db.sql" ] && grep -q 'CREATE TABLE' "$BK/db.sql" || abort_clean "the database dump looks empty"
    fi
    cp -a "$ENV_FILE" "$BK/.env"; cp -a "$COMPOSE_FILE" "$BK/docker-compose.yml"
    ( cd "$DATA_DIR" && tar --exclude='./db.sqlite3*' --exclude='./update' --exclude='./logs' --exclude='./mysql' -czf "$BK/data-files.tar.gz" . ) 2>/dev/null || log "WARNING: could not archive $DATA_DIR files"
    echo "$(installed_version)" >"$BK/VERSION"
    PRE_COMPOSE="$BK/docker-compose.yml"
    log "backup written to $BK"
}

fetch_and_stage() {
    STAGING="$WORK/staging-$$"
    rm -rf "$STAGING"; mkdir -p "$STAGING"
    local tgz="$STAGING/release.tar.gz"
    log "downloading $REMOTE_TARBALL"
    curl_gh "$REMOTE_TARBALL" -H "Accept: application/octet-stream" -o "$tgz" 2>>"$LOG" || abort_clean "download failed"
    gzip -t "$tgz" 2>/dev/null || abort_clean "downloaded archive is corrupt"
    if [ -n "$REMOTE_SHA_URL" ]; then
        local want got; want="$(curl_gh "$REMOTE_SHA_URL" -H "Accept: application/octet-stream" 2>/dev/null | awk '{print $1}' | head -n1)"
        got="$(sha256sum "$tgz" | awk '{print $1}')"
        [ -n "$want" ] && [ "$want" = "$got" ] || abort_clean "sha256 mismatch (expected ${want:-none}, got $got)"
        log "sha256 verified"
    else
        log "NOTE: the release has no .sha256 asset; integrity relies on HTTPS to GitHub only"
    fi
    safe_extract "$tgz" "$STAGING/src" 2>>"$LOG" || abort_clean "archive rejected ($(tail -n1 "$LOG"))"
    local f; for f in Dockerfile main.py requirements.txt alembic.ini VERSION app/__init__.py scripts/marzban-update.sh; do
        [ -e "$STAGING/src/$f" ] || abort_clean "the release is not a Marzban source tree ($f missing)"
    done
    local v; v="$(tr -d ' \r\n' <"$STAGING/src/VERSION")"
    if [ "$UPDATE_CHANNEL" = release ] && [ "$v" != "$REMOTE_VERSION" ]; then abort_clean "VERSION file ($v) does not match the release tag ($REMOTE_VERSION)"; fi
    REMOTE_VERSION="$v"
    python3 -m compileall -q "$STAGING/src/app" "$STAGING/src/main.py" "$STAGING/src/config.py" >/dev/null 2>&1 || abort_clean "the new source does not compile"
    bash -n "$STAGING/src/scripts/marzban-update.sh" 2>/dev/null || abort_clean "the new updater script has a syntax error"
}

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

build_image() {
    ensure_build_memory >>"$LOG" 2>&1
    NEW_TAG="marzban-hysteria2:$REMOTE_VERSION"
    [ "$UPDATE_CHANNEL" = branch ] && [ -n "$REMOTE_COMMIT" ] && NEW_TAG="$NEW_TAG-${REMOTE_COMMIT:0:7}"
    local nice=(); command -v nice >/dev/null && nice=(nice -n 19); command -v ionice >/dev/null && nice+=(ionice -c3)
    log "building $NEW_TAG in the background (the panel keeps running)"
    ${nice[@]+"${nice[@]}"} docker build -t "$NEW_TAG" "$STAGING/src" >>"$LOG" 2>&1 || abort_clean "image build failed (see $LOG)"
}

rehearse() {
    is_sqlite || { log "rehearsal skipped (non-SQLite)"; return 0; }
    local rd="$STAGING/rehearsal"; mkdir -p "$rd"; cp "$BK/db.sqlite3" "$rd/db.sqlite3"
    log "rehearsing the migration on a copy of the database (no network, live data untouched)"
    [ -f "$DATA_DIR/xray_config.json" ] && cp "$DATA_DIR/xray_config.json" "$rd/xray.json"
    local out
    out="$(docker run --rm --network none --entrypoint bash -e SQLALCHEMY_DATABASE_URL="sqlite:////rehearse/db.sqlite3" \
        -e XRAY_JSON=/rehearse/xray.json -e HYSTERIA2_DATA_DIR=/rehearse/h2 -e COUNT_PY="$COUNT_PY" -v "$rd:/rehearse" "$NEW_TAG" \
        -c 'cd /code && { alembic upgrade head >/tmp/alembic.log 2>&1 || { cat /tmp/alembic.log; exit 21; }; }; python -c "import app.routers" >/tmp/imp.log 2>&1 || echo "IMPORT-WARNING: $(tail -n 3 /tmp/imp.log | tr "\n" " ")" >&2; python -c "$COUNT_PY" /rehearse/db.sqlite3' 2>>"$LOG")" \
        || { log "rehearsal output: $(echo "$out" | tail -n 5)"; abort_clean "migration rehearsal failed on a copy of your database (nothing was changed)"; }
    local post; post="$(echo "$out" | tail -n1)"
    echo "$post" | python3 -c 'import json,sys; json.loads(sys.stdin.read())' 2>/dev/null || abort_clean "rehearsal gave no result"
    [ "$(jq_py "$post" 'd["integrity"]')" = ok ] || abort_clean "rehearsal: database integrity check failed after the migration"
    local t b a
    for t in users admins proxies; do
        b="$(jq_py "$PRE_JSON" "d['tables'].get('$t', 0)")"; a="$(jq_py "$post" "d['tables'].get('$t', 0)")"
        [ "$b" = "$a" ] || abort_clean "rehearsal: table '$t' changed from $b to $a rows; the migration would lose data"
    done
    log "rehearsal ok: users/admins/proxies unchanged, integrity ok"
}

swap_in() {
    OLD_TAG="$(grep -Eo 'image:[[:space:]]*marzban-hysteria2:[^[:space:]]+' "$COMPOSE_FILE" | head -n1 | sed -E 's/image:[[:space:]]*//')"
    local cid img; cid="$(container_id)"; img=""
    [ -n "$cid" ] && img="$(docker inspect -f '{{.Image}}' "$cid" 2>/dev/null)"
    [ -z "$img" ] && [ -n "$OLD_TAG" ] && img="$(docker image inspect -f '{{.Id}}' "$OLD_TAG" 2>/dev/null)"
    ROLLBACK_IMAGE="marzban-hysteria2:rollback-$(date +%Y%m%d%H%M%S)"
    if [ -n "$img" ]; then docker tag "$img" "$ROLLBACK_IMAGE" 2>>"$LOG" || ROLLBACK_IMAGE=""; else ROLLBACK_IMAGE=""; fi
    [ -n "$ROLLBACK_IMAGE" ] || log "WARNING: could not pin the running image for rollback; rollback will rebuild from $APP_DIR/src.prev"

    PRE_SRC="$APP_DIR/src.prev-$(installed_version)-$(date +%s)"
    mv "$APP_DIR/src" "$PRE_SRC" || return 1
    mv "$STAGING/src" "$APP_DIR/src" || { mv "$PRE_SRC" "$APP_DIR/src"; return 1; }
    cp -a "$COMPOSE_FILE" "$COMPOSE_FILE.pre-update"
    if grep -Eq 'image:[[:space:]]*marzban-hysteria2:' "$COMPOSE_FILE"; then
        sed -E -i "s#(image:[[:space:]]*)marzban-hysteria2:[^[:space:]]+#\1$NEW_TAG#" "$COMPOSE_FILE"
    else
        log "WARNING: docker-compose.yml has no marzban-hysteria2 image line; the container is recreated from ./src instead"
    fi
    local before; before="$(date +%s)"
    if is_sqlite; then      # the build took minutes: refresh the copy a failed update would go back to, so nothing added meanwhile is lost
        python3 - "$(db_host_path)" "$BK/db.sqlite3.new" <<'PY' && chmod 600 "$BK/db.sqlite3.new" && mv -f "$BK/db.sqlite3.new" "$BK/db.sqlite3" || log "WARNING: could not refresh the backup; the one from the start of the update stays"
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=60)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
    fi
    log "swapping the container now"
    dc up -d --no-deps --force-recreate "$SERVICE" >>"$LOG" 2>&1 || return 1
    log "container swapped in $(( $(date +%s) - before ))s"
    return 0
}

verify_after_swap() {
    wait_healthy "${UPDATE_HEALTH_TIMEOUT:-150}" || { log "panel did not become healthy within ${UPDATE_HEALTH_TIMEOUT:-150}s"; return 1; }
    local rc0; rc0="$(restart_count)"; sleep "${UPDATE_STABLE_SECONDS:-20}"
    healthy || { log "panel stopped answering after the swap"; return 1; }
    [ "$(restart_count)" = "$rc0" ] || { log "container restarted again (crash loop)"; return 1; }
    if is_sqlite; then
        local post; post="$(count_json "$(db_host_path)")" || return 1
        [ "$(jq_py "$post" 'd["integrity"]')" = ok ] || { log "integrity check failed after the swap"; return 1; }
        local b a; b="$(jq_py "$PRE_JSON" "d['tables'].get('users', 0)")"; a="$(jq_py "$post" "d['tables'].get('users', 0)")"
        if [ "$b" -gt 0 ] && [ "$a" -lt $(( b * 9 / 10 )) ]; then log "user count dropped from $b to $a"; return 1; fi
        log "post-swap check ok: users $b -> $a, integrity ok"
    fi
    return 0
}

rollback_live() { # rollback_live [manual]: back to the pre-update code and image
    local manual="${1:-}"
    log "ROLLBACK: restoring the previous version"
    [ -f "$COMPOSE_FILE.pre-update" ] && cp -a "$COMPOSE_FILE.pre-update" "$COMPOSE_FILE"
    if [ -n "$PRE_SRC" ] && [ -d "$PRE_SRC" ]; then
        rm -rf "$APP_DIR/src.failed"; mv "$APP_DIR/src" "$APP_DIR/src.failed" 2>/dev/null; mv "$PRE_SRC" "$APP_DIR/src"
    fi
    if [ -n "$ROLLBACK_IMAGE" ] && [ -n "$OLD_TAG" ]; then docker tag "$ROLLBACK_IMAGE" "$OLD_TAG" 2>>"$LOG"; fi
    dc up -d --no-deps --force-recreate --no-build "$SERVICE" >>"$LOG" 2>&1
    if wait_healthy "${UPDATE_HEALTH_TIMEOUT:-120}"; then log "rollback: previous version is serving again (database untouched)"; return 0; fi
    if [ "$manual" = manual ]; then
        # days of users and traffic may have been added since that backup: never throw them away without being asked
        log "rollback: the previous version does not start on the current database. The database was NOT changed. To go back to the backup as well: marzban-update rollback --with-database ($BK)"
        return 1
    fi
    log "rollback: previous code cannot run on the migrated database; restoring the database from $BK"
    if is_sqlite && [ -f "$BK/db.sqlite3" ]; then
        dc stop "$SERVICE" >>"$LOG" 2>&1
        local live; live="$(db_host_path)"
        cp -a "$live" "$live.failed-update" 2>/dev/null
        rm -f "$live-wal" "$live-shm"; cp -a "$BK/db.sqlite3" "$live"
        dc up -d --no-deps --no-build "$SERVICE" >>"$LOG" 2>&1
        wait_healthy "${UPDATE_HEALTH_TIMEOUT:-120}" && { log "rollback: database restored from the backup (changes made after the backup were lost; the failed file is kept as $live.failed-update)"; return 0; }
    fi
    log "ROLLBACK FAILED: manual action needed. Backup: $BK ; log: $LOG"
    return 1
}

refresh_drive_bot() { # the Drive bot runs from the same image: move it to the new version too (never fatal)
    dc config --services 2>/dev/null | grep -qx gdrive-bot || return 0
    [ -n "$(dc ps -q gdrive-bot 2>/dev/null)" ] || return 0
    dc up -d --no-deps --force-recreate gdrive-bot >>"$LOG" 2>&1 && log "gdrive-bot restarted on the new version" || log "WARNING: gdrive-bot could not be restarted"
}

prune_old() {
    local keep="${UPDATE_KEEP:-5}"
    [[ "$keep" =~ ^[0-9]+$ ]] && [ "$keep" -ge 2 ] || keep=5
    ls -1dt "$BACKUPS"/pre-update-* 2>/dev/null | tail -n +$((keep + 1)) | while read -r d; do rm -rf "$d"; done
    ls -1dt "$APP_DIR"/src.prev-* 2>/dev/null | tail -n +3 | while read -r d; do rm -rf "$d"; done
    docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '^marzban-hysteria2:rollback-' | sort -r | tail -n +3 | while read -r i; do docker rmi "$i" >/dev/null 2>&1; done
    docker image prune -f >/dev/null 2>&1
}

cmd_apply() {
    local force=0; [ "${1:-}" = "--force" ] && force=1
    load_conf; mkdir -p "$UPD" "$WORK" "$BACKUPS"
    exec 9>"$WORK/lock"; flock -n 9 || { say busy; exit 4; }
    [ -n "$UPDATE_REPO" ] || { say norepo; exit 1; }
    local cur; cur="$(installed_version)"
    state_set "status=updating" "step=check" "message=checking" "last_run_at=$(now)"
    REMOTE_ERR=""; fetch_remote; local rc=$?
    [ $rc -eq 0 ] || { state_set "status=idle" "step=" "check_error=${REMOTE_ERR:-}"; if [ $rc = 4 ]; then say norelease; else say unreach "${REMOTE_ERR:-}"; fi; return 3; }
    if ! update_needed && [ $force = 0 ]; then
        state_set "status=idle" "step=" "current=$cur" "latest=$REMOTE_VERSION" "update_available=false" "message=up to date"
        say uptodate "$cur"; return 0
    fi
    preflight
    step backup "backing up the database and settings"; do_backup
    step download "downloading and verifying $REMOTE_VERSION"; fetch_and_stage
    step build "building the new image (the panel keeps running)"; build_image
    step rehearse "rehearsing the database migration on a copy"; rehearse
    step swap "switching to the new version (short restart)"
    if swap_in && verify_after_swap; then
        rm -f "$WORK/failed_ref"
        refresh_drive_bot
        echo "$REMOTE_COMMIT" >"$WORK/installed_commit"
        step cleanup "cleaning up"; prune_old; rm -rf "$STAGING"
        rm -f "$COMPOSE_FILE.pre-update"
        state_set "status=idle" "step=" "current=$REMOTE_VERSION" "latest=$REMOTE_VERSION" "update_available=false" "last_result=ok" \
            "last_error=" "last_applied_at=$(now)" "previous=$cur" "message=updated to $REMOTE_VERSION" "last_backup=$BK"
        say done "$cur" "$REMOTE_VERSION"; return 0
    fi
    echo "$REMOTE_REF" >"$WORK/failed_ref"   # the nightly run does not try the same broken version again
    rollback_live; local rb=$?
    rm -rf "$STAGING"
    state_set "status=idle" "step=" "current=$(installed_version)" "last_result=$([ $rb = 0 ] && echo rolled_back || echo failed)" \
        "last_error=update to $REMOTE_VERSION failed; see log" "message=update failed" "last_backup=$BK"
    say failed "$REMOTE_VERSION" >&2
    return 1
}

cmd_auto() {
    load_conf; mkdir -p "$UPD"
    sleep "$(( RANDOM % ${UPDATE_JITTER:-600} ))"   # spread the load on GitHub
    cmd_check --quiet; local rc=$?
    log "auto check finished with code $rc"
    if [ $rc = 10 ]; then
        if [ "$UPDATE_AUTO" != on ]; then log "update available but UPDATE_AUTO is off"; return 0; fi
        if ! is_sqlite; then log "update available but automatic apply is limited to SQLite installs; run: marzban-update apply"; return 0; fi
        if [ -s "$WORK/failed_ref" ] && [ "$(cat "$WORK/failed_ref")" = "$REMOTE_REF" ]; then
            log "version $REMOTE_VERSION failed before on this server; not trying again automatically (marzban-update apply does)"; return 0
        fi
        cmd_apply
    fi
    return 0
}

cmd_rollback() {
    local manual=manual; [ "${1:-}" = "--with-database" ] && manual=""
    load_conf; mkdir -p "$UPD" "$WORK"
    exec 9>"$WORK/lock"; flock -n 9 || { say busy; exit 4; }
    detect_compose || die "docker compose not available"
    local prev; prev="$(ls -1dt "$APP_DIR"/src.prev-* 2>/dev/null | head -n1)"
    [ -n "$prev" ] || die "no previous version is kept (src.prev-* not found)"
    [ -f "$COMPOSE_FILE.pre-update" ] && cp -a "$COMPOSE_FILE.pre-update" "$COMPOSE_FILE"
    PRE_SRC="$prev"; BK="$(ls -1dt "$BACKUPS"/pre-update-* 2>/dev/null | head -n1)"
    local img; img="$(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^marzban-hysteria2:rollback-' | sort -r | head -n1)"
    ROLLBACK_IMAGE="$img"; OLD_TAG="$(grep -Eo 'marzban-hysteria2:[^[:space:]]+' "$COMPOSE_FILE" | head -n1)"
    if rollback_live "$manual"; then
        state_set "status=idle" "current=$(installed_version)" "last_result=rolled_back" "last_error=" "message=rolled back manually" "update_available=false"
    else
        state_set "status=idle" "last_result=failed" "last_error=manual rollback failed; the database was not replaced, see the log" "message=rollback failed"; return 1
    fi
}

# ------------------------------------------------------------------ timer / requests
cmd_install_timer() {
    load_conf
    mkdir -p "$UPD" && date -u +%Y-%m-%dT%H:%M:%SZ >"$UPD/helper"   # tells the panel that this host helper exists
    local bin="$BIN_DIR/marzban-update"
    if command -v systemctl >/dev/null 2>&1 && [ -d "$SYSTEMD_DIR" ] && [ "${NO_SYSTEMD:-0}" != 1 ]; then
        cat >"$SYSTEMD_DIR/marzban-update.service" <<EOF
[Unit]
Description=Marzban update check / auto update
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$bin auto
Nice=10
TimeoutStartSec=3h
EOF
        cat >"$SYSTEMD_DIR/marzban-update.timer" <<EOF
[Unit]
Description=Daily Marzban update check

[Timer]
OnCalendar=*-*-* 04:10:00
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
EOF
        cat >"$SYSTEMD_DIR/marzban-update-request.service" <<EOF
[Unit]
Description=Marzban update request from the panel

[Service]
Type=oneshot
ExecStart=$bin handle-request
TimeoutStartSec=3h
EOF
        cat >"$SYSTEMD_DIR/marzban-update-request.path" <<EOF
[Unit]
Description=Watch for update requests from the Marzban panel

[Path]
PathExists=$UPD/request
Unit=marzban-update-request.service

[Install]
WantedBy=multi-user.target
EOF
        mkdir -p "$UPD"
        systemctl daemon-reload && systemctl enable --now marzban-update.timer marzban-update-request.path >/dev/null 2>&1 \
            && echo "systemd timer + panel request watcher installed" || echo "WARNING: could not enable the systemd units" >&2
    else
        mkdir -p "$UPD"
        cat >/etc/cron.d/marzban-update <<EOF
# written by marzban-update install-timer
10 4 * * * root $bin auto >/dev/null 2>&1
* * * * * root [ -e $UPD/request ] && $bin handle-request >/dev/null 2>&1
EOF
        echo "cron jobs installed (/etc/cron.d/marzban-update)"
    fi
}
cmd_remove_timer() {
    if command -v systemctl >/dev/null 2>&1; then
        systemctl disable --now marzban-update.timer marzban-update-request.path >/dev/null 2>&1
        rm -f "$SYSTEMD_DIR"/marzban-update.{service,timer} "$SYSTEMD_DIR"/marzban-update-request.{service,path}; systemctl daemon-reload
    fi
    rm -f /etc/cron.d/marzban-update; echo "update timer removed"
}

cmd_handle_request() {
    load_conf
    local req="$UPD/request" line=""
    [ -f "$req" ] && [ ! -L "$req" ] || { rm -f "$req"; return 0; }
    line="$(head -n1 "$req" | head -c 300 | tr -cd 'A-Za-z0-9 ._/=:-')"; rm -f "$req"   # remove first: the path unit fires while the file exists
    local -a w; read -r -a w <<<"$line"
    local what="${w[0]:-}"
    case "$what" in
        check) cmd_check --quiet >/dev/null ;;
        apply)
            if [ "$UPDATE_PANEL_APPLY" != on ]; then log "panel asked for an update but UPDATE_PANEL_APPLY is off"; state_set "message=updates from the panel are disabled on the host"; return 0; fi
            cmd_apply ;;
        rollback) cmd_rollback ;;
        set-repo)   # set-repo OWNER/NAME [channel=release|branch] [branch=NAME] [auto=on|off]
            # choosing the repository = choosing the code that will run: same permission as applying an update
            if [ "$UPDATE_PANEL_APPLY" != on ]; then log "panel asked to change the repository but UPDATE_PANEL_APPLY is off"; state_set "message=updates from the panel are disabled on the host"; return 0; fi
            local repo="${w[1]:-}" a args=()
            if [ "$repo" = none ] || [ "$repo" = - ]; then UPDATE_REPO=""; save_conf; state_set "configured=false" "update_available=false" "message=repository removed"; log "update repository cleared from the panel"; return 0; fi
            for a in "${w[@]:2}"; do
                case "$a" in channel=release|channel=branch) args+=(--channel "${a#*=}") ;; auto=on|auto=off) args+=(--auto "${a#*=}") ;;
                    branch=*) args+=(--branch "${a#*=}") ;; esac
            done
            ( cmd_set_repo "$repo" ${args[@]+"${args[@]}"} ) >>"$LOG" 2>&1 && { log "update repository set from the panel: $repo"; load_conf; cmd_check --quiet >/dev/null; } \
                || { state_set "message=invalid repository settings"; log "rejected set-repo request"; } ;;
        tune)       # tune PROFILE [udp=on|off] [fastopen=on|off] [mtu=on|off] [ipv6=off|keep] [conntrack=on|off] [stability=on|off]
            local prof="${w[1]:-}" a targs=()
            case "$prof" in low|medium|full|auto) targs+=(--profile "$prof") ;; *) log "rejected tune request"; return 0 ;; esac
            for a in "${w[@]:2}"; do
                case "$a" in udp=on|udp=off|fastopen=on|fastopen=off|mtu=on|mtu=off|ipv6=off|ipv6=keep|conntrack=on|conntrack=off|stability=on|stability=off) targs+=("--${a%%=*}" "${a#*=}") ;; esac
            done
            local tool="$BIN_DIR/marzban-tune"; [ -x "$tool" ] || tool="$APP_DIR/src/scripts/marzban-tune.sh"
            log "host tuning requested from the panel: ${targs[*]}"
            APP_DIR="$APP_DIR" DATA_DIR="$DATA_DIR" "$tool" apply "${targs[@]}" >>"$LOG" 2>&1 && state_set "tune_result=ok" "tune_at=$(now)" || state_set "tune_result=failed" "tune_at=$(now)" ;;
        *) log "ignored unknown panel request" ;;
    esac
}

cmd_set_repo() {
    load_conf
    local repo="${1:-}"; shift || true
    [[ "$repo" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9._-]+$ && "${repo#*/}" != "." && "${repo#*/}" != ".." ]] || die "repository must look like OWNER/NAME"
    UPDATE_REPO="$repo"
    while [ $# -gt 0 ]; do
        case "$1" in
            --branch) [[ "${2:-}" =~ ^[A-Za-z0-9._/-]+$ ]] || die "bad branch"; UPDATE_BRANCH="$2"; shift 2 ;;
            --channel) case "${2:-}" in release|branch) UPDATE_CHANNEL="$2" ;; *) die "channel is release or branch" ;; esac; shift 2 ;;
            --auto) case "${2:-}" in on|off) UPDATE_AUTO="$2" ;; *) die "auto is on or off" ;; esac; shift 2 ;;
            --proxy) UPDATE_PROXY="${2:-}"; shift 2 ;;
            --token) UPDATE_TOKEN="${2:-}"; shift 2 ;;
            *) die "unknown option $1" ;;
        esac
    done
    save_conf; echo "saved $CONF"; cmd_config
}
cmd_config() {
    load_conf
    echo "repo     : ${UPDATE_REPO:-<not set>}"; echo "channel  : $UPDATE_CHANNEL (branch $UPDATE_BRANCH)"
    echo "auto     : $UPDATE_AUTO"; echo "panel    : $UPDATE_PANEL_APPLY"; echo "proxy    : ${UPDATE_PROXY:-<none>}"
    echo "token    : $([ -n "$UPDATE_TOKEN" ] && echo set || echo '<none>')"; echo "installed: $(installed_version)"
}
cmd_status() { cat "$STATE" 2>/dev/null || echo '{"message":"no state yet"}'; echo; tail -n 15 "$LOG" 2>/dev/null; }
cmd_backups() { ls -1dt "$BACKUPS"/pre-update-* 2>/dev/null || echo "no backups"; }

case "${1:-}" in
    check)          shift; cmd_check "$@" ;;
    apply)          shift; cmd_apply "$@" ;;
    auto)           cmd_auto ;;
    rollback)       shift; cmd_rollback "$@" ;;
    status)         cmd_status ;;
    set-repo)       shift; cmd_set_repo "$@" ;;
    config)         cmd_config ;;
    handle-request) cmd_handle_request ;;
    install-timer)  cmd_install_timer ;;
    remove-timer)   cmd_remove_timer ;;
    backups)        cmd_backups ;;
    -h|--help|help|"") sed -n 2,15p "$0" ;;
    *) echo "unknown command: $1" >&2; exit 2 ;;
esac
