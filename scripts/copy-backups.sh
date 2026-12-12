#!/bin/sh
# Run on the Docker host so the web app never needs the rclone credentials.
set -eu
if [ "$#" -ne 2 ] || [ ! -d "$1" ]; then
    echo "Usage: copy-backups.sh /path/to/backup_data/_data crypt-remote-name" >&2
    exit 2
fi
if ! rclone listremotes --type crypt --exact | grep -Fxq -- "$2:"; then
    echo "Set up an rclone crypt remote for the scoreboard backups." >&2
    exit 1
fi
# Retry the last hour after a network outage. Never propagate local rotation as deletions.
exec rclone copy "$1" "$2:" --max-depth 1 --max-age 1h --no-traverse --immutable \
    --include '/rcj-{daily,hourly,live}-*.dump'
