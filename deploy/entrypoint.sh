#!/bin/sh
# Railway (and Docker) mount volumes owned by root. Start as root only to hand /data to the app user,
# then drop privileges for the server process.
#
# Only the top-level folders are chowned: everything inside was created by the app user, and a recursive
# chown on every boot grows with the number of stored audits (audit M-7).
set -e
DATA="${ABATTOIR_DATA_DIR:-/data}"
if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA" "$DATA/audits" "$DATA/llm_cache"
    chown abattoir:abattoir "$DATA" "$DATA/audits" "$DATA/llm_cache" /app/data 2>/dev/null || true
    exec setpriv --reuid=abattoir --regid=abattoir --init-groups "$@"
fi
exec "$@"
