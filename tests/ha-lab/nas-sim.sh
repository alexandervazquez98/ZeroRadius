#!/usr/bin/env bash
# NAS simulator for the HA lab (runs inside a freeradius image: needs radclient).
# Every SIM_INTERVAL s: Access-Request for the test user to SIM_PRIMARY, falling
# back to SIM_SECONDARY on no reply; Accounting Start/Stop with a unique
# Acct-Session-Id and one syslog line to the site node. One CSV line per
# attempt: epoch_ms,kind,id,server,result
set -uo pipefail

SIM_SITE=${SIM_SITE:?site letter}
SIM_PRIMARY=${SIM_PRIMARY:?primary RADIUS server}
SIM_SECONDARY=${SIM_SECONDARY:?secondary RADIUS server}
SIM_SYSLOG=${SIM_SYSLOG:-$SIM_PRIMARY}
SIM_SECRET=${SIM_SECRET:-labsecret}
SIM_USER=${SIM_USER:-labuser}
SIM_PASS=${SIM_PASS:-labpass}
SIM_INTERVAL=${SIM_INTERVAL:-1}
SIM_TIMEOUT=${SIM_TIMEOUT:-3}
SIM_RESULTS=${SIM_RESULTS:-/res/sim-$SIM_SITE.csv}
SIM_IP=$(hostname -i 2>/dev/null | awk '{print $1}')

now_ms() { date +%s%3N; }
log() { printf '%s,%s,%s,%s,%s\n' "$(now_ms)" "$1" "$2" "$3" "$4" >>"$SIM_RESULTS"; }

# request KIND ID PORT TYPE ACCEPT_PATTERN ATTRS - primary, then secondary.
# One retry per server; a Reject is an answer (no failover), like a NAS.
request() {
    local kind=$1 id=$2 port=$3 type=$4 accept=$5 attrs=$6 srv out
    for srv in "$SIM_PRIMARY" "$SIM_SECONDARY"; do
        out=$(printf '%s\n' "$attrs" | radclient -t "$SIM_TIMEOUT" -r 1 -x "$srv:$port" "$type" "$SIM_SECRET" 2>&1)
        if grep -q "$accept" <<<"$out"; then
            log "$kind" "$id" "$srv" ok
            return 0
        elif grep -q 'Access-Reject' <<<"$out"; then
            log "$kind" "$id" "$srv" reject
            return 0
        fi
        log "$kind" "$id" "$srv" timeout
    done
    return 1
}

acct() { # acct START|STOP ID
    local extra=''
    [[ $1 == Stop ]] && extra=$'\nAcct-Session-Time = 1\nAcct-Terminate-Cause = User-Request'
    request "acct-${1,,}" "$2" 1813 acct 'Accounting-Response' \
        "User-Name = \"$SIM_USER\"
Acct-Status-Type = $1
Acct-Session-Id = \"$2\"
NAS-IP-Address = ${SIM_IP:-127.0.0.1}$extra"
}

syslog_line() { # syslog_line ID
    if { printf '<134>labsim: %s\n' "$1" >"/dev/udp/$SIM_SYSLOG/514"; } 2>/dev/null; then
        log syslog "$1" "$SIM_SYSLOG" sent
    else
        log syslog "$1" "$SIM_SYSLOG" failed
    fi
}

n=0
while :; do
    n=$((n + 1))
    id="lab${SIM_SITE}-$(date +%s)-$n"
    # Accounting and syslog run beside the auth loop so a dead server never
    # slows the auth cadence more than its own timeouts do.
    ( acct Start "$id"; sleep 0.2; acct Stop "$id"; syslog_line "$id" ) &
    request auth "$id" 1812 auth 'Access-Accept' \
        "User-Name = \"$SIM_USER\"
User-Password = \"$SIM_PASS\"
Calling-Station-Id = \"$id\"
NAS-Identifier = \"labsim-$SIM_SITE\""
    sleep "$SIM_INTERVAL"
done
