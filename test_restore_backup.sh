#!/bin/bash
# Распаковывает указанный архив или последний из каталога резервных копий.
# Проверяет целостность шести SQLite-баз и наличие ключевых таблиц.
# На новом сервере архивы создаёт deploy/backup.sh.
#
# Запуск:
#   chmod +x test_restore_backup.sh
#   ./test_restore_backup.sh

set -e

BACKUP_DIR="${BACKUP_DIR:-${MUSCULATA_DATA_DIR:-/var/lib/musculata}/backups}"
umask 077
TMP_DIR=$(mktemp -d)
trap 'rm -rf -- "$TMP_DIR"' EXIT

LATEST=${1:-}
if [ -z "$LATEST" ]; then
    echo "=== Ищу самый свежий бэкап в $BACKUP_DIR ==="
    LATEST=$(ls -t -- "$BACKUP_DIR"/musculata-db-*.tar.gz 2>/dev/null | head -1)
fi

if [ ! -f "$LATEST" ]; then
    echo "❌ Архив не найден: ${LATEST:-$BACKUP_DIR}"
    exit 1
fi

echo "Нашёл: $LATEST"
echo "Возраст: $(( ($(date +%s) - $(stat -c %Y "$LATEST")) / 3600 )) часов назад"
echo

echo "=== Разворачиваю во временную папку $TMP_DIR ==="
tar -xzf "$LATEST" -C "$TMP_DIR"
echo

FAILED=0

for db in orders.db subscriptions.db referrals.db consent.db pack4.db oath_events.db; do
    DB_PATH="$TMP_DIR/$db"
    echo "--- $db ---"

    if [ ! -f "$DB_PATH" ]; then
        echo "  ❌ Файла нет в архиве вообще!"
        FAILED=1
        continue
    fi

    # Проверка целостности самого файла SQLite
    INTEGRITY=$(sqlite3 "$DB_PATH" "PRAGMA integrity_check;" 2>&1 || echo "ОШИБКА ОТКРЫТИЯ")
    if [ "$INTEGRITY" != "ok" ]; then
        echo "  ❌ Файл повреждён или не открывается: $INTEGRITY"
        FAILED=1
        continue
    fi
    echo "  ✅ Файл цел (integrity_check: ok)"

    # Проверяем, что в базе есть таблицы.
    TABLES=$(sqlite3 "$DB_PATH" ".tables" 2>&1)
    if [ -z "$TABLES" ]; then
        echo "  ❌ В базе вообще нет таблиц"
        FAILED=1
        continue
    fi
    echo "  Таблицы: $TABLES"

    # Проверяем ключевые таблицы и выводим число строк.
    case "$db" in
        orders.db)        MAIN_TABLE="orders" ;;
        subscriptions.db)  MAIN_TABLE="subscriptions" ;;
        referrals.db)       MAIN_TABLE="referrals" ;;
        consent.db)          MAIN_TABLE="consent" ;;
        pack4.db)          MAIN_TABLE="pack4_composition pack4_claims" ;;
        oath_events.db)    MAIN_TABLE="oath_events" ;;
    esac
    for table in $MAIN_TABLE; do
        if COUNT=$(sqlite3 "$DB_PATH" "SELECT COUNT(*) FROM $table;" 2>&1); then
            echo "  Строк в $table: $COUNT"
        else
            echo "  ❌ Не удалось прочитать $table: $COUNT"
            FAILED=1
        fi
    done
    echo
done

if [ "$FAILED" -eq 1 ]; then
    echo "❌ Проверка архива не прошла. Причины указаны выше."
    exit 1
else
    echo "✅ Все 6 баз из архива прошли проверку."
fi
