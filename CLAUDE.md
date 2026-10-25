# BoltBot — правила для Claude Code

Бот управляет нативным Android-приложением только по скриншотам: Claude видит экран и вызывает инструменты, Python-оркестратор выполняет действия через ADB. Подробности: [docs/epic-1-vision-zero-trust.md](docs/epic-1-vision-zero-trust.md).

## Архитектура

- **Стек:** Python 3.10+, `asyncio`, ADB через `asyncio.create_subprocess_exec`, Anthropic SDK (`AsyncAnthropic`), Pillow.
- **Запрещено:** Appium, UIAutomator, Selenium. С устройством работаем только через ADB CLI: `adb shell ...`, `adb exec-out screencap -p`, `adb get-state`.
- **Vision-first:** навигация только по скриншотам (PNG → Base64 → Claude Vision). Никаких XML-дампов и `uiautomator dump`. Исключение: `dumpsys window` используется только в барьере безопасности (проверка пакета в фокусе), не для навигации.
- **Модули (зависимости в одну сторону):**
  - [adb_engine.py](adb_engine.py) — ADB и подготовка скриншота, без логики агента;
  - [vision_agent.py](vision_agent.py) — клиент Claude, `SYSTEM_PROMPT`, `TOOLS`, история диалога;
  - [main.py](main.py) — оркестратор и `SecretGuard`;
  - [config.py](config.py) — `.env`, валидация, таблица `SECRET_PLACEHOLDERS`.

## Zero-Trust (критично)

1. **Секреты** не хардкодятся. API-ключ берёт SDK из `ANTHROPIC_API_KEY`; логин/пароль — из `APP_LOGIN` / `APP_PASSWORD`. `Settings` секреты не хранит: значение читается через `os.getenv()` только в момент ввода.
2. **Плейсхолдеры:** системный промпт велит модели передавать в `type_text` ровно `$SECRET_LOGIN` / `$SECRET_PASSWORD`. Новый секрет = строка в `SECRET_PLACEHOLDERS` + строка в блоке `<credentials>` промпта.
3. **Перехват:** `SecretGuard.resolve()` подменяет плейсхолдер на значение из `os.getenv()` перед `input text` и:
   - принимает плейсхолдер только как весь аргумент целиком;
   - вводит секрет, только если в фокусе `APP_PACKAGE`;
   - отклоняет текст, содержащий реальное значение секрета (признак утечки в контекст модели).
4. **Передача в ADB:** секрет уходит в device shell через **stdin**, а не аргументом, чтобы его не было в командной строке процесса `adb` на хосте.
5. **Логирование:** нельзя выводить в `print()`/логи команды и значения с секретами. Для секретов `stderr` ADB заменяется на `<redacted>`; сообщения об ошибках экранирования не цитируют текст. Модели в `tool_result` возвращается только плейсхолдер. Логгеры `httpx` / `httpcore` / `anthropic` держим на `WARNING` (иначе в лог попадут тела запросов со скриншотами).

## Стиль и ревью

- I/O рабочего цикла (ADB, сеть) асинхронный. Subprocess — только `asyncio.create_subprocess_exec` со списком аргументов; `create_subprocess_shell` не использовать (shell-инъекции, секрет в командной строке). CPU-работу (Pillow) выносить в `asyncio.to_thread`.
- Ошибки ADB: у каждой команды таймаут `ADB_TIMEOUT_SEC` (по таймауту процесс убивается), ненулевой код → `AdbError`. Скрипт падает с понятным логом и кодом выхода, а не зависает.
- Коды выхода: `0` успех, `1` задача не выполнена, `2` конфигурация, `3` ADB, `4` Anthropic API.
- Ошибки отдельных действий не прерывают цикл: они возвращаются модели как `tool_result` с `is_error: true`.
- История диалога только дописывается (append-only): не удалять и не менять старые сообщения (prompt cache и thinking-блоки).
- Скриншот уменьшаем сами (`SCREENSHOT_MAX_EDGE`) и пересчитываем координаты через `ScreenFrame.to_device()`.
- `input text` поддерживает только печатный ASCII.
- Переменные модели используют префикс `BOT_` (`BOT_MODEL`, `BOT_EFFORT`, …), не `CLAUDE_*`: их выставляет сам Claude Code.
