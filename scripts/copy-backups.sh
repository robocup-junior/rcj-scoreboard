#!/bin/sh
# Run on the Docker host so the web app never needs the rclone credentials.
set -eu
if [ "$#" -ne 3 ] || [ ! -d "$1" ]; then
    echo "Usage: copy-backups.sh /path/to/backup_data/_data /path/to/media_data/_data crypt-remote-name" >&2
    exit 2
fi
dumps=$1
media=$2
remote=$3
if ! rclone listremotes --type crypt --exact | grep -Fxq -- "$remote:"; then
    echo "Set up an rclone crypt remote for the scoreboard backups." >&2
    exit 1
fi

# Retry the last hour, including failed media transfers. Skip idle slots.
set -- --max-depth 1 --max-age 1h --include '/rcj-{daily,hourly,live,manual}-*.dump'
recent=$(rclone lsf "$dumps" --files-only "$@")
[ -n "$recent" ] || exit 0

# Local dump rotation must never remove remote snapshots.
rclone copy "$dumps" "$remote:" --no-traverse --immutable "$@"
if [ ! -d "$media" ]; then
    echo "Cannot back up uploads: missing media directory $media" >&2
    exit 2
fi

# Only mirror the media subtree. Keep replaced and deleted files alongside it.
stamp=$(date -u +%Y%m%dT%H%M%SZ)
exec rclone sync "$media" "$remote:media" --backup-dir "$remote:media-versions/$stamp"
