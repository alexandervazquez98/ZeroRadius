#!/usr/bin/env bash
# ZeroRadius (#335): recover the server files of a lost primary (.env,
# certificates, local overrides, configuration history) from the encrypted copy
# in the database. Asks for the recovery key created in the panel.
#
#   scripts/backup/restore-files.sh --list      copies in this node's database
#   scripts/backup/restore-files.sh             decrypt the newest one to a directory
#   scripts/backup/restore-files.sh --apply     decrypt it and put the files in place
#
# Options:
#   --copy ID          another copy of --list
#   --from-backup DIR  read the newest full backup in DIR/full instead of the
#                      running database: a new server, where the .env that opens
#                      the database is what has to be recovered
#   --out DIR          where to decrypt (default ./recovered-files-<time>)
#   last argument      database container (default radius-db)
#
# --apply never replaces a file that exists:
# - no .env here (new server): every file is put in place;
# - with an .env (promoted replica): it gets the settings it lacks, except those
#   of each node (name, role, addresses, backups, profiles), after a copy in
#   .env.bak-<time>. Settings and files that differ are listed, not changed.
# - the configuration history goes to the Oxidized volume when that has none.
#
# The recovery key is read without echo (or from standard input) and never
# reaches a command line or the disk. The decrypted directory holds passwords:
# delete it when the recovery is finished.
#
# Exit codes: 0 done, 1 refused or failed, 2 docker or the database cannot be
# reached.

# shellcheck disable=SC2016  # container-side scripts expand inside the container
set -uo pipefail

ZR_ROOT="${ZR_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
IMAGE="mariadb:10.11"

die() {
    local code="$1"
    shift
    echo "ERROR: $*" >&2
    exit "$code"
}
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }

LIST="" APPLY="" COPY="" FROM="" OUT="" DB="radius-db"
while (( $# )); do
    case "$1" in
        --list) LIST=1; shift ;;
        --apply) APPLY=1; shift ;;
        --copy) [[ $# -ge 2 ]] || die 1 "--copy needs an id of --list."; COPY="$2"; shift 2 ;;
        --from-backup) [[ $# -ge 2 ]] || die 1 "--from-backup needs a directory."; FROM="$2"; shift 2 ;;
        --out) [[ $# -ge 2 ]] || die 1 "--out needs a directory."; OUT="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        -*) die 1 "unknown option $1 (see --help)." ;;
        *) DB="$1"; shift ;;
    esac
done
[[ -z "$COPY" || "$COPY" =~ ^[0-9]+$ ]] || die 1 "--copy '$COPY' is not a number."

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK="$(mktemp -d)"
TEMP_DB=""
SCRATCH=""
cleanup() {
    [[ -n "$TEMP_DB" ]] && docker rm -f "$TEMP_DB" >/dev/null 2>&1
    [[ -n "$SCRATCH" ]] && docker volume rm -f "$SCRATCH" >/dev/null 2>&1
    rm -rf "$WORK"
}
trap cleanup EXIT

# --- where the copy is read from ------------------------------------------------

if [[ -n "$FROM" ]]; then
    [[ -d "$FROM/full" ]] || die 1 "no full backups in $FROM/full."
    FROM="$(cd "$FROM" && pwd)"
    FULL="$(find "$FROM/full" -maxdepth 1 -type f -name '*.mbstream.gz' | sort | tail -n 1)"
    [[ -n "$FULL" ]] || die 1 "no full backups in $FROM/full."
    echo "Reading ${FULL##*/} (it is unpacked to a temporary volume)..." >&2
    SCRATCH="zr-files-$$"
    TEMP_DB="zr-files-db-$$"
    docker volume create "$SCRATCH" >/dev/null || die 2 "cannot create the docker volume $SCRATCH."
    docker run --rm -e "ZR_FULL=${FULL##*/}" -v "$FROM:/backups:ro" -v "$SCRATCH:/var/lib/mysql" --entrypoint bash "$IMAGE" -c '
set -eo pipefail
gzip -dc "/backups/full/$ZR_FULL" | mbstream -x -C /var/lib/mysql
mariadb-backup --prepare --target-dir=/var/lib/mysql >/tmp/log 2>&1 || { tail -n 5 /tmp/log >&2; exit 1; }
chown -R mysql:mysql /var/lib/mysql' || die 1 "cannot prepare ${FULL##*/}."
    # No network and no passwords: reachable through docker exec only.
    docker run -d --name "$TEMP_DB" --network none -v "$SCRATCH:/var/lib/mysql" --user mysql \
        --entrypoint mariadbd "$IMAGE" --skip-grant-tables --skip-networking --skip-log-bin \
        --skip-slave-start >/dev/null || die 2 "cannot start a temporary database."
    tries=60
    until docker exec "$TEMP_DB" mariadb -N -e "SELECT 1" >/dev/null 2>&1; do
        (( tries-- > 0 )) || die 1 "the temporary database did not start: $(docker logs "$TEMP_DB" 2>&1 | tail -n 3)"
        sleep 1
    done
else
    docker inspect "$DB" >/dev/null 2>&1 || die 2 "cannot find the container '$DB' (on a new server use --from-backup)."
fi

query() {
    if [[ -n "$TEMP_DB" ]]; then
        docker exec "$TEMP_DB" mariadb --max-allowed-packet=64M -N -r -e "$1"
    else
        docker exec -e "ZR_SQL=$1" "$DB" \
            sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb --max-allowed-packet=64M -uroot -N -r -e "$ZR_SQL"'
    fi
}

SCHEMA="$(query "SELECT table_schema FROM information_schema.tables WHERE table_name = 'server_file_copies' LIMIT 1")" \
    || die 2 "the database does not answer."
[[ -n "$SCHEMA" ]] || die 1 "this database has no copies of the server files (it is older than them)."

if [[ -n "$LIST" ]]; then
    printf 'ID\tDate (UTC)\tNode\tBytes\tRecovery key\n'
    query "SELECT c.id, DATE_FORMAT(c.created_at, '%Y-%m-%d %H:%i'), c.node_name, c.size_bytes, k.fingerprint
           FROM $SCHEMA.server_file_copies c JOIN $SCHEMA.server_file_keys k ON k.id = c.key_id ORDER BY c.id DESC"
    exit 0
fi

ROW="$(query "SELECT c.id, c.sha256, k.fingerprint, DATE_FORMAT(c.created_at, '%Y-%m-%dT%H:%iZ'), c.node_name
              FROM $SCHEMA.server_file_copies c JOIN $SCHEMA.server_file_keys k ON k.id = c.key_id
              ${COPY:+WHERE c.id = $COPY} ORDER BY c.id DESC LIMIT 1")" || die 2 "the database does not answer."
[[ -n "$ROW" ]] || die 1 "copy ${COPY:-of the server files} not found (see --list)."
read -r ID SHA FINGERPRINT CREATED NODE <<<"$ROW"
echo "Copy $ID of $NODE, $CREATED, recovery key $FINGERPRINT."

query "SELECT TO_BASE64(data) FROM $SCHEMA.server_file_chunks WHERE copy_id = $ID ORDER BY seq" \
    | base64 -d >"$WORK/copy" || die 1 "cannot read copy $ID."
[[ "$(sha256sum <"$WORK/copy" | cut -d' ' -f1)" == "$SHA" ]] || die 1 "copy $ID is damaged; try another one of --list."

# --- recovery key ----------------------------------------------------------------

if [[ -t 0 ]]; then
    read -rs -p "Recovery key: " KEY
    echo
else
    IFS= read -r KEY || true
fi
KEY="$(printf '%s' "$KEY" | tr -d ' \r-' | tr 'A-F' 'a-f')"
KEY="${KEY#ZRK1}"
[[ "$KEY" =~ ^[0-9a-f]{64}$ ]] || die 1 "that is not a recovery key: it is ZRK1- and 8 groups of 8 characters."

OUT="${OUT:-$PWD/recovered-files-$STAMP}"
[[ -e "$OUT" ]] && die 1 "$OUT exists already."
(umask 077 && mkdir -p "$OUT") || die 1 "cannot create $OUT."
OUT="$(cd "$OUT" && pwd)"

# The key and the clear content stay in memory (tmpfs) until the whole copy is
# authenticated. 30310201...: an EC private key (P-256) from its 32 bytes.
printf '%s\n' "$KEY" | docker run --rm -i --network none --tmpfs /work:mode=0700 \
    -v "$WORK:/in:ro" -v "$OUT:/out" --entrypoint bash "$IMAGE" -c '
set -eo pipefail
IFS= read -r hex
printf "$(printf "%s" "30310201010420${hex}a00a06082a8648ce3d030107" | sed "s/../\\\\x&/g")" >/work/key.der
openssl ec -inform DER -in /work/key.der -out /work/key.pem 2>/dev/null
openssl cms -decrypt -binary -inform DER -in /in/copy -inkey /work/key.pem -out /work/files.tar 2>/dev/null
tar -x -p --numeric-owner -f /work/files.tar -C /out'
if [[ "$?" != 0 ]]; then
    rmdir "$OUT" 2>/dev/null
    die 1 "cannot open copy $ID: it needs recovery key $FINGERPRINT."
fi
unset KEY
echo "Decrypted to $OUT (it holds passwords: delete it when you finish)."

if [[ -z "$APPLY" ]]; then
    echo "Nothing was put in place; --apply does it."
    exit 0
fi

# --- put the files in place --------------------------------------------------------

PROJECT=""
[[ -z "$FROM" ]] && PROJECT="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$DB" 2>/dev/null)"
[[ -z "$PROJECT" ]] && PROJECT="${COMPOSE_PROJECT_NAME:-$(sed -n 's/^COMPOSE_PROJECT_NAME=//p' "$OUT/server/.env" 2>/dev/null | tail -n 1 | tr -d "\"'\r")}"
if [[ -z "$PROJECT" ]]; then
    PROJECT="$(basename "$ZR_ROOT" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')"
fi
for v in oxidized_data radius_certs; do
    docker volume inspect "${PROJECT}_$v" >/dev/null 2>&1 \
        || docker volume create --label "com.docker.compose.project=$PROJECT" --label "com.docker.compose.volume=$v" \
            "${PROJECT}_$v" >/dev/null || die 2 "cannot create the volume ${PROJECT}_$v."
done

docker run --rm --network none -e "ZR_STAMP=$STAMP" -v "$OUT:/out:ro" -v "$ZR_ROOT:/zr" \
    -v "${PROJECT}_oxidized_data:/vol-oxidized" -v "${PROJECT}_radius_certs:/vol-radius-certs" --entrypoint bash "$IMAGE" -c '
set -eo pipefail
src=/out/server
new=""
if [ ! -e /zr/.env ]; then
    new=1
    cp -p "$src/.env" /zr/.env
    echo ".env: recovered."
else
    # Settings of each node: never copied from the lost primary.
    own="^(NODE_ROLE|.*_BIND_ADDRESS|MARIADB_.*|NODE_NAME|DB_PRIMARY_.*|DB_LOCAL_.*|DB_BIND_.*|SYSLOG_FORWARD_.*|HA_PRIMARY_NAME|COMPOSE_.*|BACKUP_.*|OXIDIZED_SSH_DIR)$"
    added=""; differ=""; skipped=""; manual=""; : >/tmp/add; : >/tmp/names
    # Every way Compose accepts: "export NAME=", "NAME =", leading spaces.
    setting="^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=(.*)$"
    value() { # value FILE NAME: as Compose reads it, without quotes; "" when empty
        local v
        v="$(tr -d "\r" <"$1" | sed -n -E "s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=[[:space:]]*(.*)$/\2/p" | tail -n 1)"
        # Spaces or a comment after the closing quote.
        v="$(printf "%s" "$v" | sed -E "s/^(\"[^\"]*\"|$q[^$q]*$q)[[:space:]]*(#.*)?$/\1/")"
        case "$v" in
            \"\"*|"$q$q"*|"#"*) return ;;
            \"*\") v="${v#?}"; v="${v%?}" ;;
            "$q"*"$q") v="${v#?}"; v="${v%?}" ;;
        esac
        printf "%s" "$v" | sed "s/[[:space:]]*$//"
    }
    q="$(printf "\047")"
    while IFS= read -r name; do
        theirs="$(value "$src/.env" "$name")"
        mine="$(value /zr/.env "$name")"
        [ -n "$theirs" ] || continue
        if [ -n "$mine" ]; then
            [ "$mine" = "$theirs" ] || [[ "$name" =~ $own ]] || differ="$differ $name"
        elif [[ "$name" =~ $own ]]; then
            skipped="$skipped $name"
        elif [[ "$theirs" == \"* || "$theirs" == "$q"* ]]; then
            manual="$manual $name" # a value of several lines
        else
            tr -d "\r" <"$src/.env" | grep -E "^[[:space:]]*(export[[:space:]]+)?$name[[:space:]]*=" | tail -n 1 >>/tmp/add
            echo "^[[:space:]]*(export[[:space:]]+)?$name[[:space:]]*=" >>/tmp/names
            added="$added $name"
        fi
    done < <(tr -d "\r" <"$src/.env" | sed -n -E "s/$setting/\2/p" | awk "!seen[\$0]++")
    if [ -s /tmp/add ]; then
        cp -p /zr/.env "/zr/.env.bak-$ZR_STAMP"
        # Without the empty lines of the settings that are added.
        grep -v -E -f /tmp/names /zr/.env >/tmp/env || true
        { cat /tmp/env; [ -z "$(tail -c 1 /tmp/env)" ] || echo; echo "# Recovered from the lost primary, $ZR_STAMP"; cat /tmp/add; } >/tmp/new
        cat /tmp/new >/zr/.env
    fi
    echo ".env: settings added:${added:- none}."
    [ -z "$differ" ] || echo ".env: different here, not changed:$differ."
    [ -z "$manual" ] || echo ".env: values of several lines, add them by hand:$manual."
    [ -z "$skipped" ] || echo ".env: of each node, not added:$skipped."
fi
put() { # put SOURCE_DIR TARGET_DIR LABEL
    local f rel
    [ -d "$1" ] || return 0
    while IFS= read -r -d "" f; do
        rel="${f#"$1"/}"
        if [ ! -e "$2/$rel" ]; then
            # New directories keep the owner of the original ones.
            (cd "$1" && cp -p --parents "$rel" "$2/")
            echo "$3/$rel: recovered."
        elif ! cmp -s "$f" "$2/$rel"; then
            echo "$3/$rel: different here, not changed."
        fi
    done < <(find "$1" -type f -print0 | sort -z)
}
for d in certs config config/oxidized-ssh backend/dictionaries; do
    [ -d "/zr/$d" ] || { mkdir -p "/zr/$d"; chown --reference=/zr/.env "/zr/$d"; }
done
put "$src/certs" /zr/certs certs
put "$src/config/oxidized-ssh" /zr/config/oxidized-ssh config/oxidized-ssh
put "$src/backend/dictionaries" /zr/backend/dictionaries backend/dictionaries
if [ -f "$src/docker-compose.override.yml" ]; then
    if [ -n "$new" ] && [ ! -e /zr/docker-compose.override.yml ]; then
        cp -p "$src/docker-compose.override.yml" /zr/
        echo "docker-compose.override.yml: recovered."
    else
        echo "docker-compose.override.yml: not put in place, review it in the decrypted directory."
    fi
fi
if [ -d /out/radius-certs ]; then
    if [ -z "$(ls -A /vol-radius-certs)" ]; then
        cp -a /out/radius-certs/. /vol-radius-certs/
        echo "RADIUS certificates: recovered."
    else
        echo "RADIUS certificates: this node has its own, not changed."
    fi
fi
if [ -d /out/oxidized/repo ]; then
    if [ -n "$(find /vol-oxidized/repo -path "*/refs/heads/*" -type f 2>/dev/null)" ] || ls /vol-oxidized/repo/*.git/packed-refs >/dev/null 2>&1; then
        echo "Configuration history: this node has one, not changed."
    else
        # With the owner of the Oxidized volume.
        cp -a /out/oxidized/repo /vol-oxidized/
        chown --reference=/out/oxidized/repo /vol-oxidized 2>/dev/null || true
        echo "Configuration history: recovered."
    fi
fi' || die 1 "the files could not be put in place; they are in $OUT."
echo "Review the list above, then apply the settings with ./scripts/start.sh up -d."
