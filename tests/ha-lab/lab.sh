#!/usr/bin/env bash
# Isolated 3-node HA lab on one Linux Docker host (#160): a = primary,
# b and c = replicas, plus one NAS simulator per replica site. See README.md.
# Nothing is published on host ports; everything lives under $LAB and the
# containers/network prefixed "zrhal".
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ZR_REPO=${ZR_REPO:-$HOME/zeroradius}
ZR_ENV=${ZR_ENV:-$ZR_REPO/.env}
LAB=${LAB:-$HOME/zr-halab}
SIM_IMAGE=${SIM_IMAGE:-freeradius/freeradius-server:3.2.3}
P=zrhal
NET=${P}net
RES=$LAB/results
NODES=(a b c)
NAS_SECRET=labsecret
LAB_USER=labuser
LAB_PASS=labpass

die() { echo "lab: $*" >&2; exit 1; }

usage() {
    cat <<USAGE
Usage: lab.sh COMMAND [ARGS]
  setup REF            clone REF of \$ZR_REPO, build nodes a b c, seed, start simulators
  teardown             remove containers, network, volumes and \$LAB
  status               containers, replication per replica, node_heartbeats
  radius-stop NODE     stop the node's FreeRADIUS container
  radius-start NODE
  node-stop NODE       stop every container of the node
  node-start NODE
  cut NODE             disconnect the node (and its site simulator) from the inter-site network
  restore NODE
  promote NODE         promote a replica (old primary must be down) and move the aliases
  repoint NODE         point a remaining replica at the new primary
  rejoin NODE          bring a stopped old primary back as a replica (role, recreate, reseed)
  mark LABEL           write a marker into the results (slice reports)
  report [FROM [TO]]   auth gaps, failover time, sent vs stored, replication
  help
NODE is one of: ${NODES[*]}. Env: ZR_REPO ZR_ENV LAB SIM_INTERVAL SIM_TIMEOUT
USAGE
}

node_role() { sed -n 's/^NODE_ROLE=//p' "$LAB/$1/.env" | tail -1; }
primary_node() { cat "$LAB/primary" 2>/dev/null || echo a; }
now_ms() { date +%s%3N; }

c() { # c NODE compose-args...
    local n=$1; shift
    local files=(-f docker-compose.yml)
    [[ $(node_role "$n") == replica ]] && files+=(-f docker-compose.replica.yml)
    (cd "$LAB/$n" && docker compose -p "$P$n" "${files[@]}" -f "$LAB/lab-$n.yml" "$@")
}

sql() { docker exec -i "$P$1-db" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot -N "$MYSQL_DATABASE"'; }

alias_to() { # alias_to ALIAS CONTAINER: the alias moves, one holder at a time
    local ctr
    for ctr in $(docker network inspect "$NET" -f '{{range .Containers}}{{.Name}} {{end}}'); do
        if docker inspect "$ctr" -f "{{json .NetworkSettings.Networks.$NET.Aliases}}" | grep -q "\"$1\""; then
            docker network disconnect -f "$NET" "$ctr"
        fi
    done
    docker network disconnect -f "$NET" "$2" 2>/dev/null
    docker network connect --alias "$1" "$NET" "$2"
}

subnets() { docker network inspect "$1" -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' | tr ' ' '\n' | grep -v ':' | grep .; }

write_node() { # NODE REF REPLICATION_PASSWORD
    local n=$1 ref=$2 repl=$3 role=replica src
    [[ $n == a ]] && role=primary
    git clone -q "$ZR_REPO" "$LAB/$n" || die "clone of $ZR_REPO failed"
    git -C "$LAB/$n" checkout -q "$ref" || die "ref $ref not found in $ZR_REPO"
    src=$ZR_ENV
    [[ -f $src ]] || src=$LAB/$n/.env.example
    install -m 600 "$src" "$LAB/$n/.env" || die "no .env source"
    cat >>"$LAB/$n/.env" <<EOT
NODE_ROLE=$role
NODE_NAME=$P-$n
DB_PRIMARY_HOST=db-primary
DB_LOCAL_HOST=db
DB_REPLICATION_PASSWORD=$repl
SYSLOG_FORWARD_URL=http://panel:8000/syslog/ingest
SYSLOG_FORWARD_TLS_VERIFY=false
RADIUS_STATUS_SECRET=labstatus$repl
HEARTBEAT_INTERVAL=15
NODE_STALE_SECONDS=60
BACKUP_DIR=$LAB/backups-$n
EOT
    cat >"$LAB/lab-$n.yml" <<EOT
services:
  db: {container_name: $P$n-db, networks: [default, $NET]}
  backend: {container_name: $P$n-backend, ports: !reset [], networks: [default, $NET]}
  syslog: {container_name: $P$n-syslog, ports: !reset [], networks: [default, $NET]}
  radius: {container_name: $P$n-radius, ports: !reset [], networks: [default, $NET]}
  frontend: {container_name: $P$n-frontend, ports: !reset []}
  backup: {container_name: $P$n-backup}
networks:
  $NET: {external: true}
EOT
}

seed() { # test user and the NAS rows (CIDR of every lab network) on the primary
    local net sn
    {
        echo "INSERT INTO radcheck (username, attribute, op, value) VALUES ('$LAB_USER','Cleartext-Password',':=','$LAB_PASS');"
        for net in "$NET" "${NODES[@]/#/$P}"; do
            [[ $net == "$NET" ]] || net=${net}_default
            for sn in $(subnets "$net"); do
                echo "INSERT INTO nas (nasname, shortname, type, secret) VALUES ('$sn','lab-$net','other','$NAS_SECRET');"
            done
        done
    } | sql a
}

start_sim() { # start_sim SITE (b|c): local node first, node a second
    local s=$1 name=$P-sim-$1
    docker rm -f "$name" >/dev/null 2>&1
    docker create --name "$name" --user root --network "$P${s}_default" --entrypoint bash \
        -v "$HERE/nas-sim.sh:/sim/nas-sim.sh:ro" -v "$RES:/res" \
        -e SIM_SITE="$s" -e SIM_PRIMARY="$P$s-radius" -e SIM_SECONDARY="${P}a-radius" \
        -e SIM_SYSLOG="$P$s-syslog" -e SIM_SECRET="$NAS_SECRET" -e SIM_USER="$LAB_USER" -e SIM_PASS="$LAB_PASS" \
        -e SIM_INTERVAL="${SIM_INTERVAL:-1}" -e SIM_TIMEOUT="${SIM_TIMEOUT:-3}" \
        "$SIM_IMAGE" /sim/nas-sim.sh >/dev/null || die "cannot create simulator $s"
    docker network connect "$NET" "$name" && docker start "$name" >/dev/null
}

cmd_setup() {
    local ref=${1:-} repl n
    [[ -n $ref ]] || die "usage: setup REF"
    [[ -e $LAB ]] && die "$LAB exists; run teardown first"
    mkdir -p "$RES" || die "cannot create $RES"
    docker network create "$NET" >/dev/null || die "cannot create network $NET"
    repl=$(openssl rand -hex 16)
    for n in "${NODES[@]}"; do write_node "$n" "$ref" "$repl"; done
    git -C "$LAB/a" log --oneline -1
    c a up -d --build --wait db backend syslog || die "node a failed to start"
    alias_to db-primary "${P}a-db" || die "alias setup failed"
    alias_to panel "${P}a-backend" || die "alias setup failed"
    echo a >"$LAB/primary"
    for n in b c; do
        c "$n" up -d --build --wait db syslog || die "node $n failed to start"
        (cd "$LAB/$n" && ./scripts/ha/join-replica.sh "$P$n-db") || die "join of $n failed"
    done
    seed || die "seed failed"
    for _ in $(seq 1 30); do # the nas rows must reach the replicas before their radius starts
        [[ $(echo "SELECT COUNT(*) FROM nas;" | sql c) -gt 0 ]] && break
        sleep 2
    done
    for n in "${NODES[@]}"; do c "$n" up -d --build radius || die "radius $n failed to start"; done
    for n in b c; do : >"$RES/sim-$n.csv"; start_sim "$n" || die "simulator $n failed"; done
    echo "lab ready: $(basename "$LAB"), primary a; simulators b and c running"
}

cmd_teardown() {
    local n
    docker rm -f "$P-sim-b" "$P-sim-c" >/dev/null 2>&1
    for n in "${NODES[@]}"; do
        [[ -d $LAB/$n ]] && c "$n" down -v --remove-orphans >/dev/null 2>&1
    done
    docker network rm "$NET" >/dev/null 2>&1
    if [[ -d $LAB ]]; then # simulator results are root-owned
        docker run --rm -v "$LAB:/l" alpine sh -c 'rm -rf /l/* /l/.[!.]*'
        rmdir "$LAB"
    fi
    echo "lab removed"
}

cmd_status() {
    local n
    docker ps -a --filter "name=^$P" --format 'table {{.Names}}\t{{.Status}}'
    for n in "${NODES[@]}"; do
        [[ -d $LAB/$n && $(node_role "$n") == replica ]] || continue
        docker inspect -f '{{.State.Running}}' "$P$n-db" 2>/dev/null | grep -q true || continue
        echo "== replication $n"
        (cd "$LAB/$n" && ./scripts/ha/replication-status.sh "$P$n-db")
    done
    echo "== node_heartbeats (primary $(primary_node))"
    echo "SELECT node_name, node_role, sent_at, received_at, replication_lag_seconds lag, queue_backlog backlog FROM node_heartbeats ORDER BY node_name;" | sql "$(primary_node)"
}

node_ctrs() { # containers to cut: the node's own plus its site simulator
    local s
    for s in db backend syslog radius; do
        docker inspect "$P$1-$s" >/dev/null 2>&1 && echo "$P$1-$s"
    done
    docker inspect "$P-sim-$1" >/dev/null 2>&1 && echo "$P-sim-$1"
}

connect_net() { # reconnect keeping the primary's stable aliases
    local ctr=$1 pn alias=()
    pn=$(primary_node)
    [[ $ctr == "$P$pn-db" ]] && alias=(--alias db-primary)
    [[ $ctr == "$P$pn-backend" ]] && alias=(--alias panel)
    docker network connect ${alias[@]+"${alias[@]}"} "$NET" "$ctr"
}

cmd_cut() { local ctr; for ctr in $(node_ctrs "$1"); do docker network disconnect "$NET" "$ctr"; done; }
cmd_restore() { local ctr; for ctr in $(node_ctrs "$1"); do connect_net "$ctr"; done; }

cmd_promote() {
    local n=$1 old
    old=$(primary_node)
    (cd "$LAB/$n" && ./scripts/ha/promote.sh "$P$n-db") || die "promote.sh failed"
    # a stopped old primary must not come back holding the stable aliases
    docker network disconnect -f "$NET" "$P$old-db" 2>/dev/null
    docker network disconnect -f "$NET" "$P$old-backend" 2>/dev/null
    # As the runbook (#180): start the primary-only services, keep db, radius
    # and syslog running so the site keeps authenticating.
    c "$n" up -d --build --no-recreate --wait db backend syslog radius || die "node $n failed to start as primary"
    alias_to db-primary "$P$n-db" || die "alias move failed"
    alias_to panel "$P$n-backend" || die "alias move failed"
    echo "$n" >"$LAB/primary"
}

cmd_repoint() { (cd "$LAB/$1" && ./scripts/ha/repoint.sh "$P$1-db"); }

cmd_rejoin() {
    local n=$1
    [[ $n != "$(primary_node)" ]] || die "node $n is the current primary"
    # `node-start` would revive the old containers with NODE_ROLE=primary:
    # change the role first, then recreate so the replica settings apply.
    # promote.sh commented out DB_PRIMARY_HOST; a replica needs the stable name.
    sed -i -e 's/^NODE_ROLE=.*/NODE_ROLE=replica/' \
        -e 's/^# *DB_PRIMARY_HOST=\([^ ]*\).*/DB_PRIMARY_HOST=\1/' "$LAB/$n/.env"
    grep -q '^DB_PRIMARY_HOST=' "$LAB/$n/.env" || echo 'DB_PRIMARY_HOST=db-primary' >>"$LAB/$n/.env"
    docker rm -f "$P$n-backend" >/dev/null 2>&1 || true
    c "$n" up -d --build --wait db syslog radius || die "node $n failed to start as a replica"
    (cd "$LAB/$n" && ./scripts/ha/join-replica.sh --reseed "$P$n-db") || die "join-replica.sh failed"
}

cmd_mark() {
    local label=${1:?label} f
    label=${label//,/_}
    for f in "$RES"/sim-*.csv; do printf '%s,mark,%s,,\n' "$(now_ms)" "$label" >>"$f"; done
    echo "$(date -u +%FT%TZ) $label" >>"$RES/marks.log"
}

stored_ids() { # what the current primary holds, one "kind<TAB>text" line each
    sql "$(primary_node)" <<'EOT'
SELECT 'acct-start', acctsessionid FROM radacct WHERE acctsessionid LIKE 'lab%';
SELECT 'acct-stop', acctsessionid FROM radacct WHERE acctsessionid LIKE 'lab%' AND acctstoptime IS NOT NULL;
SELECT 'postauth', calling_station_id FROM radpostauth WHERE calling_station_id LIKE 'lab%';
SELECT 'syslog', message FROM syslog_events WHERE message LIKE '%lab%';
EOT
}

cmd_report() {
    local args=(--csv "$RES"/sim-*.csv --stored "$RES/stored.txt")
    stored_ids >"$RES/stored.txt" || die "cannot read the primary"
    [[ -n ${1:-} ]] && args+=(--from "$1")
    [[ -n ${2:-} ]] && args+=(--to "$2")
    python3 "$HERE/analyze.py" "${args[@]}" || die "analysis failed"
    cmd_status
}

valid_node() { [[ " ${NODES[*]} " == *" ${1:-} "* && -d $LAB/${1:-} ]] || die "unknown node '${1:-}' (one of: ${NODES[*]})"; }

cmd=${1:-help}
shift || true
case $cmd in
    setup) cmd_setup "$@" ;;
    teardown) cmd_teardown ;;
    status) cmd_status ;;
    report) cmd_report "$@" ;;
    mark) cmd_mark "$@" ;;
    radius-stop) valid_node "${1:-}"; docker stop "$P$1-radius" ;;
    radius-start) valid_node "${1:-}"; docker start "$P$1-radius" ;;
    node-stop) valid_node "${1:-}"; c "$1" stop ;;
    node-start) valid_node "${1:-}"; c "$1" start ;;
    cut) valid_node "${1:-}"; cmd_cut "$1" ;;
    restore) valid_node "${1:-}"; cmd_restore "$1" ;;
    promote) valid_node "${1:-}"; cmd_promote "$1" ;;
    repoint) valid_node "${1:-}"; cmd_repoint "$1" ;;
    rejoin) valid_node "${1:-}"; cmd_rejoin "$1" ;;
    help | -h | --help) usage ;;
    *) usage >&2; exit 2 ;;
esac
