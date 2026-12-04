#!/bin/bash
set -euo pipefail
umask 077

data_dir=${MUSCULATA_DATA_DIR:-/var/lib/musculata}
backup_dir=${BACKUP_DIR:-"$data_dir/backups"}
data_dir=$(cd -- "$data_dir" && pwd -P)
mkdir -p -- "$backup_dir"
backup_dir=$(cd -- "$backup_dir" && pwd -P)
stage=$(mktemp -d "$backup_dir/.musculata-backup.XXXXXXXX")
[[ "$stage" == "$backup_dir"/.musculata-backup.* ]]
trap 'rm -rf -- "$stage"' EXIT

# Copy the payment outbox before its destination queue. An event moved
# between snapshots can then appear in both copies, which deduplicate by ID.
databases=(subscriptions.db oath_events.db orders.db referrals.db consent.db pack4.db)
for db in "${databases[@]}"; do
    (cd -- "$stage" && sqlite3 -readonly "$data_dir/$db" '.timeout 10000' ".backup '$db'")
    if [[ $(sqlite3 -readonly "$stage/$db" 'PRAGMA integrity_check;') != ok ]]; then
        printf 'SQLite integrity check failed: %s\n' "$db" >&2
        exit 1
    fi
done

archive="musculata-db-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
tar -czf "$stage/$archive" -C "$stage" "${databases[@]}"
mv -- "$stage/$archive" "$backup_dir/$archive"
find "$backup_dir" -maxdepth 1 -type f -name 'musculata-db-*.tar.gz' -mtime +14 -delete
printf 'Backup saved: %s/%s\n' "$backup_dir" "$archive"
