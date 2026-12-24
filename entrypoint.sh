#!/bin/sh
# Volume на Railway монтируется от root: отдаём его пользователю app и сбрасываем права.
set -e
if [ "$(id -u)" = "0" ]; then
    mkdir -p "${DATA_DIR:-/data}"
    chown -R app:app "${DATA_DIR:-/data}"
    exec setpriv --reuid=app --regid=app --clear-groups python -m app
fi
exec python -m app
