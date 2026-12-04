
# Musculata на Windows

Для нового сервера Ubuntu 24.04 см. [развёртывание через SSH](deploy/README.md).

Открой папку проекта в VS Code. Для запуска по F5 нужны расширения Python и Python Debugger.

1. В `.env.local` заполни `TEST_BOT_TOKEN` и `TEST_BOT_USERNAME` отдельного тестового бота из BotFather. Если файла нет, скопируй `.env.local.example`. `TEST_ADMIN_CHAT_ID` необязателен и нужен для команд администратора.
2. Выбери **Musculata: тестовый бот (polling)** в разделе **Run and Debug** и нажми **F5**. Для запуска из PowerShell используй:

   ```powershell
   .\.venv\Scripts\python.exe local.py
   ```

Для нового клона создай окружение и установи зависимости один раз. В командах ниже `python` должен указывать на установленный Python 3.10 или новее.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest
Copy-Item .env.local.example .env.local
```

Запуск проверяет имя бота через Telegram и останавливается, если у него активен вебхук. Настройки вебхука он не меняет. Локальные базы, аналитика и журналы сохраняются в `.local-data`. Платежи, запросы к магазину и выдача доступа к каналу и чату отключены. Для остановки нажми Ctrl+C.

Тесты запускаются командой `.\.venv\Scripts\python.exe -m pytest`. Для тестов восстановления резервных копий нужны Bash и SQLite CLI в `PATH`.
