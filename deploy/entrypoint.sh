#!/bin/sh
# Railway (and Docker) mount volumes owned by root. Start as root only to hand /data to the app user,
# then drop privileges for the server process.
set -e
if [ "$(id -u)" = "0" ]; then
    mkdir -p "${ABATTOIR_DATA_DIR:-/data}"
    chown -R abattoir:abattoir "${ABATTOIR_DATA_DIR:-/data}" /app/data 2>/dev/null || true
    exec setpriv --reuid=abattoir --regid=abattoir --init-groups "$@"
fi
exec "$@"
