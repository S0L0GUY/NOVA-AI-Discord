#!/bin/sh
# Runs NOVA as whoever owns config.yaml on the server instead of as root, so the
# files she writes belong to that person. Docker creates missing folders as root,
# so those are handed over first.
set -e
owner=$(stat -c %u:%g config.yaml)
for folder in data json logs images; do
    mkdir -p "$folder"
    if [ "$(stat -c %u "$folder")" = 0 ]; then
        chown "$owner" "$folder" || true
    fi
done
exec setpriv --reuid="${owner%:*}" --regid="${owner#*:}" --clear-groups "$@"
