# Развёртывание Musculata на Ubuntu 24.04 через SSH

Подготовьте домен для бота. В примерах замените `bot.example.com` своим доменом, а `SERVER_IP` и `SSH_USER` адресом и пользователем SSH. Направьте A-запись на сервер. Добавляйте AAAA только при рабочем IPv6.

## 1. Передать код

Из корня проекта в Windows PowerShell соберите архив текущих файлов. В архив входят исходники, тесты, шаблон настроек и конфигурация развёртывания. Рабочие настройки и данные остаются локально.

```powershell
@'
import subprocess
import tarfile
from pathlib import Path

files = subprocess.check_output(
    ["git", "ls-files", "-c", "-o", "--exclude-standard", "-z"]
).decode("utf-8").split("\0")
root_files = {".env.example", "requirements.txt", "products.json", "README.md", "test_restore_backup.sh"}
secret_keys = {
    "BOT_TOKEN", "TEST_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET",
    "YOOKASSA_PROVIDER_TOKEN", "X_BOT_TOKEN", "X_WP_SECRET",
}
for line in Path(".env.example").read_text(encoding="utf-8").splitlines():
    key, _, value = line.removeprefix("export ").partition("=")
    if key.strip() in secret_keys and value.strip():
        raise SystemExit(f"Archive refused: .env.example contains a value for {key.strip()}")

with tarfile.open("musculata-release.tar.gz", "w:gz") as archive:
    for name in sorted(set(filter(None, files))):
        path = Path(name)
        if not path.is_file() or path.is_symlink():
            continue
        if len(path.parts) == 1 and (name in root_files or path.suffix == ".py"):
            archive.add(path, arcname=name)
        elif len(path.parts) == 2 and (
            (path.parts[0] == "tests" and path.suffix == ".py")
            or (path.parts[0] == "deploy" and path.suffix in {".md", ".conf", ".sh", ".service", ".timer"})
            or name == "media/placeholder.png"
        ):
            archive.add(path, arcname=name)
'@ | .\.venv\Scripts\python.exe -
if ($LASTEXITCODE -ne 0) { throw 'Archive creation failed' }
tar -tzf musculata-release.tar.gz
scp musculata-release.tar.gz SSH_USER@SERVER_IP:~/
ssh SSH_USER@SERVER_IP
```

## 2. Распаковать код на подготовленном VPS

Пользователь и группа `musculata`, Nginx, Certbot, SQLite, Python и виртуальное окружение уже есть. Выполните эти команды для первого развёртывания в пустой каталог приложения.

```bash
sudo tar --no-same-owner -xzf "$HOME/musculata-release.tar.gz" -C /opt/musculata/app
sudo chown -R root:musculata /opt/musculata/app
sudo chmod -R u=rwX,g=rX,o= /opt/musculata/app
sudo -u musculata test ! -w /opt/musculata/app
sudo -u musculata test ! -w /opt/musculata/.venv
sudo /opt/musculata/.venv/bin/python -m pip install -r /opt/musculata/app/requirements.txt
sudo -u musculata /opt/musculata/.venv/bin/python -m pip check
sudo -u musculata /opt/musculata/.venv/bin/python -c 'import sqlite3,sys; print(sys.version); print(sqlite3.sqlite_version); assert sqlite3.sqlite_version_info >= (3,35,0)'
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw status
```

Сохраните действующее правило SSH. Если входящие соединения фильтруются и в панели VPS, разрешите там TCP 80/443. Gunicorn доступен локально на `127.0.0.1:8000`.

## 3. Настроить приложение и HTTPS

```bash
cd /opt/musculata/app
sudo install -d -o root -g root -m 0750 /etc/musculata
sudo test -e /etc/musculata/bot.env || sudo install -o root -g root -m 0600 .env.example /etc/musculata/bot.env
sudoedit /etc/musculata/bot.env
sudo install -m 0644 deploy/musculata.nginx.conf /etc/nginx/sites-available/musculata
sudoedit /etc/nginx/sites-available/musculata
sudo ln -s /etc/nginx/sites-available/musculata /etc/nginx/sites-enabled/musculata
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
sudo certbot --nginx --redirect -d bot.example.com
sudo nginx -t
sudo certbot renew --dry-run
```

Конфигурация использует уже объявленные зоны `per_ip` (10 запросов в секунду на IP) и `conn_per_ip`. На трёх вебхуках начальные пороги допускают всплеск до 30 запросов сверх темпа без искусственной задержки и до 12 одновременных запросов на IP. Общий IP сайта или Telegram расходует общий лимит зоны. При первом запуске ограничения работают в режиме наблюдения. Проверьте журнал Nginx на срабатывания при обычной нагрузке и подтвердите с сайтом повторы после `429`. Затем уберите обе директивы `*_dry_run on`, проверьте `sudo nginx -t` и перезагрузите конфигурацию. При включённых ограничениях Nginx вернёт `429` при превышении любого порога.

В Nginx укажите свой `server_name`. В `bot.env` задайте `BOT_TOKEN`, имя именно этого бота в `BOT_USERNAME`, `PUBLIC_WEBHOOK_URL=https://bot.example.com` и отдельный `TELEGRAM_WEBHOOK_SECRET` (сгенерируйте командой `openssl rand -hex 32`). Храните секреты в файле с правами `0600`. Не используйте тот же токен для polling. Оставьте `MUSCULATA_DATA_DIR=/var/lib/musculata`. ID администратора, канала и чата добавляйте при необходимости.

Для первого запуска оставьте `YOOKASSA_PROVIDER_TOKEN`, `X_BOT_TOKEN` и `X_WP_SECRET` пустыми и не регистрируйте адреса на сайте. Бот сможет отвечать в Telegram. Выставление счетов и HTTP-запросы к магазину отключены, входящие вебхуки магазина отклоняются с `401`. Перед включением оплаты Telegram подтвердите применимость правил Telegram Stars к членству. Сайт подключайте после согласования формата уведомлений и политики повторов.

## 4. Запустить веб-сервер и фоновые задачи

```bash
cd /opt/musculata/app
sudo install -m 0644 deploy/musculata-*.service deploy/musculata-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/musculata-*.service /etc/systemd/system/musculata-backup.timer
sudo systemctl enable --now musculata-webhooks
curl -fsS https://bot.example.com/health
sudo ls -l /var/lib/musculata/*.db
sudo systemctl enable --now musculata-worker
sudo journalctl -u musculata-webhooks -u musculata-worker -n 100 --no-pager
```

Файл `bot.env` читает systemd от root. Процессы работают под `musculata` с `ProtectSystem=strict`. `StateDirectory=musculata` оставляет `/var/lib/musculata` доступным для записи SQLite, аналитики и файла диагностики. Логи идут в journal, запись байткода Python отключена, временные файлы используют приватный `/tmp`. Утилиты выгрузки и обработки каталога запускайте отдельно от служб, в рабочей копии с правом записи.

Если первый запрос успел прийти до запуска воркера, повторите его через несколько секунд. При импорте приложения создаются `orders.db`, `subscriptions.db`, `referrals.db`, `consent.db`, `pack4.db` и `oath_events.db`. `/health` проверяет доступность HTTP, а диагностика БД и запуск очереди видны в журнале. Явно задан один синхронный Gunicorn-воркер, поскольку корзина и диалоги хранятся в его памяти. При перезапуске они сбрасываются. Перед открытием оплаты проверьте задержку pre-checkout: Telegram ждёт ответ не больше 10 секунд.

Фоновая служба сама регистрирует `/telegram-webhook` и запускает синхронизацию с магазином, сверку доступа и проверку заморозок. Проверьте запись об успешной регистрации и отправьте `/start` новому боту. Если регистрация не удалась, исправьте настройки и перезапустите `musculata-worker`. Старый вебхук отдельно удалять не нужно.

Для магазина укажите `X_BOT_TOKEN` для исходящих запросов и `X_WP_SECRET` для входящих. Передайте интегратору адреса `https://bot.example.com/webhook/payment-success` и `https://bot.example.com/webhook/missing-items`. Сайт передаёт `X-WP-Secret` в HTTP-заголовке. После настройки перезапустите обе службы. Вызов без заголовка должен дать `401`, а корректные события проверяйте на тестовом заказе. При включении синхронизации отдельно проверьте, что очередь сайта принимает события. Зелёный `/health` этого не подтверждает.

## 5. Проверить бэкап и включить расписание

```bash
sudo systemctl start musculata-backup.service
sudo -u musculata bash /opt/musculata/app/test_restore_backup.sh
sudo systemctl enable --now musculata-backup.timer
systemctl list-timers musculata-backup.timer
```

Таймер запускается ежедневно в 03:00 по времени сервера. Бэкап не использует `bot.env`. Скрипт копирует шесть баз через SQLite `.backup`, проверяет целостность и публикует готовый архив в `/var/lib/musculata/backups`. Локальные архивы старше 14 суток удаляются. Храните защищённую копию вне сервера. Для согласованного снимка всех файлов остановите обе службы перед ручным бэкапом.

Для восстановления сначала проверьте нужный архив командой `sudo -u musculata bash /opt/musculata/app/test_restore_backup.sh /var/lib/musculata/backups/ИМЯ_АРХИВА.tar.gz`. Проверка распаковывает архив во временный каталог и проверяет целостность всех шести баз и наличие основных таблиц. Рабочие базы она не заменяет.

Затем остановите таймер, дождитесь завершения активного бэкапа и остановите `musculata-worker` и `musculata-webhooks`. Сохраните текущие базы вместе с их файлами `-wal`, `-shm` и `-journal`, если они есть. Распакуйте проверенный архив в отдельный каталог. Перед установкой полного комплекта баз уберите старые служебные файлы из рабочего каталога. Установите восстановленные базы в `/var/lib/musculata` с владельцем `musculata:musculata` и правами `0600`. Если уже были реальные оплаты, сверьте операции после даты снимка. После проверки запустите обе службы и таймер.
