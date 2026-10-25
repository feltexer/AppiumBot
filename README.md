# BoltBot

AI-бот, который управляет нативным Android-приложением **только по скриншотам**: Claude анализирует экран и вызывает инструменты, а оркестратор выполняет действия через ADB. Реальные логин и пароль модель никогда не видит: она оперирует плейсхолдерами `$SECRET_LOGIN` / `$SECRET_PASSWORD`, а подстановка происходит на стороне Python перед передачей в ADB.

## Быстрый старт

Требуется Python 3.10+ и [Android platform-tools](https://developer.android.com/tools/releases/platform-tools) (`adb` в `PATH`).

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # заполнить ANTHROPIC_API_KEY, APP_LOGIN, APP_PASSWORD, APP_PACKAGE
adb devices                 # устройство должно быть в статусе "device"
.venv\Scripts\python main.py
```

Коды выхода: `0` — успех, `1` — задача не выполнена, `2` — конфигурация, `3` — ADB, `4` — Anthropic API.

## Структура

| Файл | Назначение |
|---|---|
| [config.py](config.py) | Загрузка и валидация `.env` |
| [adb_engine.py](adb_engine.py) | Асинхронный ADB: скриншот → Base64, тап, ввод текста |
| [vision_agent.py](vision_agent.py) | Клиент Claude, системный промпт, схема инструментов |
| [main.py](main.py) | Оркестратор и барьер секретов (`SecretGuard`) |

## Документация

- [Эпик 1. Vision-инфраструктура и Zero-Trust безопасность](docs/epic-1-vision-zero-trust.md): архитектура, модель угроз, конфигурация, ограничения и бэклог.
