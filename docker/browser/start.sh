#!/bin/bash
set -euo pipefail

readonly BROWSER=10002
readonly RELAY=10003
readonly CONTROL_PORT=9222
readonly RELAY_PORT=9223
# Unanswered questions in a row, not elapsed time: the clock jumps when the computer sleeps.
readonly MISSES_WHEN_STUCK=6
readonly MISSES_WHILE_STARTING=30
# A resume of the largest size that is accepted arrives as base64 in one message.
readonly LARGEST_MESSAGE=$((32 * 1024 * 1024))
readonly BLOCKED_RANGES=(
    0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24
    192.0.2.0/24 192.88.99.0/24 192.168.0.0/16 198.18.0.0/15 198.51.100.0/24 203.0.113.0/24
    224.0.0.0/4 240.0.0.0/4
    # Azure's platform address, public in form but reachable only from inside its machines.
    168.63.129.16/32
)

drop_to() {
    local user=$1
    shift
    exec setpriv --reuid "$user" --regid "$user" --clear-groups \
        --inh-caps=-all --bounding-set=-all --no-new-privs "$@"
}

# The kernel enforces this, so neither a page nor a taken-over browser can get round it.
close_the_private_network() {
    local gateway range
    gateway=$(ip -4 route show default | awk '{print $3}')
    if [[ -n $gateway ]]; then
        # The host reaches a container from the gateway address; only containers may take control.
        iptables -A INPUT -p tcp -s "$gateway" --dport "$RELAY_PORT" \
            -j REJECT --reject-with icmp-admin-prohibited
    fi
    iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    # Docker's name server, which moves to a port of its own choosing.
    iptables -A OUTPUT -d 127.0.0.11 -j ACCEPT
    iptables -A OUTPUT -d 127.0.0.1 -p tcp --dport "$CONTROL_PORT" \
        -m owner --uid-owner "$RELAY" -j ACCEPT
    # The health check and the watch over the browser.
    iptables -A OUTPUT -d 127.0.0.1 -p tcp --dport "$RELAY_PORT" \
        -m owner --uid-owner 0 -j ACCEPT
    # "Prohibited", so that a test can tell these rules from a port that is merely closed.
    for range in "${BLOCKED_RANGES[@]}"; do
        iptables -A OUTPUT -d "$range" -j REJECT --reject-with icmp-admin-prohibited
    done
    iptables -A OUTPUT -p tcp -m multiport --dports 80,443 -j ACCEPT
    iptables -A OUTPUT -p udp --dport 443 -j ACCEPT
    iptables -A OUTPUT -j REJECT --reject-with icmp-admin-prohibited
    ip6tables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    ip6tables -A OUTPUT -j REJECT --reject-with icmp6-adm-prohibited
}

answers() (
    exec 3<>"/dev/tcp/127.0.0.1/$RELAY_PORT" || exit 1
    printf 'GET /json/version HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n' "$RELAY_PORT" >&3
    read -r -t 5 status <&3 && [[ $status == *" 200 "* ]] || exit 1
    # Read to the end: closing on unread data resets the connection, which socat logs each time.
    while IFS=$': \r' read -r -t 5 name value _ <&3 && [[ -n $name ]]; do
        [[ ${name,,} == content-length ]] && length=$value
    done
    read -r -t 5 -N "${length:?}" _ <&3
)

# Returns when a process has ended or the browser is stuck; the container then ends with it.
watch_over() {
    local misses=0 allowed=$MISSES_WHILE_STARTING pid state
    while ((misses < allowed)); do
        for pid in "$@"; do
            read -r _ _ state _ 2>/dev/null <"/proc/$pid/stat" && [[ $state != Z ]] || return 0
        done
        if answers 2>/dev/null; then
            misses=0 allowed=$MISSES_WHEN_STUCK
        else
            ((misses += 1))
        fi
        sleep 1
    done
}

if [[ ${1:-} == watch ]]; then
    shift
    watch_over "$@"
    exit 1
fi

start_chromium() {
    export DISPLAY=:99 HOME=/tmp/home
    # Xvfb creates this only when it runs as root.
    mkdir -m 1777 /tmp/.X11-unix

    (drop_to "$BROWSER" Xvfb "$DISPLAY" -screen 0 1280x900x24 -nolisten tcp) &
    started+=($!)
    for _ in {1..100}; do
        [[ -S /tmp/.X11-unix/X99 ]] && break
        sleep 0.1
    done

    (drop_to "$BROWSER" chromium \
        --remote-debugging-port="$CONTROL_PORT" \
        --user-data-dir=/tmp/profile \
        --window-size=1280,900 \
        --enable-automation \
        --no-first-run \
        --no-startup-window \
        --no-default-browser-check \
        --password-store=basic \
        --disable-background-networking \
        --disable-breakpad \
        --disable-component-extensions-with-background-pages \
        --disable-component-update \
        --disable-default-apps \
        --disable-domain-reliability \
        --disable-extensions \
        --disable-gpu \
        --disable-sync \
        --metrics-recording-only \
        --no-pings \
        --disable-features=AutofillServerCommunication,InitialWebUI,MediaRouter,OptimizationHints,PreloadTopChromeWebUI,TopChromeWebUIPrerendering,Translate,WebUIOmniboxPopup,AimEnabled,NetworkTimeServiceQuerying,PreconnectToSearch \
        --log-level=3) &
    started+=($!)

    (drop_to "$RELAY" socat \
        "TCP-LISTEN:$RELAY_PORT,fork,reuseaddr,keepalive,keepidle=60,keepintvl=10,keepcnt=3" \
        "TCP:127.0.0.1:$CONTROL_PORT") &
    started+=($!)
}

# It needs no relay: other than Chromium, it answers other containers itself.
start_lightpanda() {
    export HOME=/tmp/home LIGHTPANDA_DISABLE_TELEMETRY=true
    # What it logs of a page can quote what was typed into it.
    (drop_to "$BROWSER" lightpanda serve \
        --host 0.0.0.0 \
        --port "$RELAY_PORT" \
        --load-resources iframe \
        --cdp-max-message-size "$LARGEST_MESSAGE" \
        --disable-metrics \
        --log-level fatal) &
    started+=($!)
}

readonly KIND=${1:-chromium}
started=()
close_the_private_network
"start_$KIND"

# Nothing is left to do that needs a capability. The shell stays root, so that docker-init, which
# can no longer signal other users, can still stop it.
exec setpriv --inh-caps=-all --bounding-set=-all --no-new-privs \
    bash "$0" watch "${started[@]}"
