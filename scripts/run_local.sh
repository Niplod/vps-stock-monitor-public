#!/usr/bin/env bash
set -euo pipefail
umask 077

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mkdir -p logs

# Keep the same lock file across runs, including during log rotation.
exec 9>logs/monitor.lock
flock -n -E 75 9 || {
    lock_status=$?
    if (( lock_status == 75 )); then
        exit 0
    fi
    exit "$lock_status"
}

log_file=logs/monitor.log

log() {
    printf '%(%Y-%m-%dT%H:%M:%S%z)T %s\n' -1 "$1"
}

log_output() {
    local line
    while IFS= read -r line || [[ -n $line ]]; do
        log "$line"
    done
}

run_monitor() {
    if [[ -f .env ]]; then
        set -a
        source ./.env || return $?
        set +a
    fi
    # libcurl expects the lowercase spelling for http_proxy.
    local proxy
    for proxy in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY; do
        if [[ -v $proxy ]]; then
            export "${proxy,,}=${!proxy}"
        fi
    done

    local python=python3
    if [[ -x .venv/bin/python ]]; then
        python=.venv/bin/python
    fi
    exec "$python" -u monitor.py "$@"
}

status=0
{
    log '开始运行'
    run_monitor "$@" 2>&1 | log_output || status=$?
    log "运行结束，退出码 $status"
} >> "$log_file"

if (( $(wc -l < "$log_file") > 2000 )); then
    temp_log=$(mktemp logs/.monitor.log.XXXXXX)
    trap 'rm -f -- "$temp_log"' EXIT
    tail -n 2000 -- "$log_file" > "$temp_log"
    mv -f -- "$temp_log" "$log_file"
fi

exit "$status"
