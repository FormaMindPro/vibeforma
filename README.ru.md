<p align="center">
  <a href="https://vibeforma.pro/ru/">
    <img src="docs/screenshots/readme-hero-ru.png" alt="VibeForma — локальная голосовая диктовка, встречи и транскрибация файлов для Windows" width="100%">
  </a>
</p>

<h1 align="center">VibeForma</h1>

<p align="center">
  <strong>Говорите на Windows — чистый текст появляется прямо у курсора.</strong><br>
  Локально, с русским в приоритете, бесплатно и под лицензией MIT. Без облака, аккаунта и телеметрии.
</p>

<p align="center">
  <a href="https://github.com/FormaMindPro/vibeforma/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/FormaMindPro/vibeforma/ci.yml?branch=main&amp;label=CI&amp;style=flat-square" alt="CI"></a>
  <a href="https://github.com/FormaMindPro/vibeforma/releases"><img src="https://img.shields.io/github/v/release/FormaMindPro/vibeforma?label=release&amp;style=flat-square" alt="Последний релиз"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/FormaMindPro/vibeforma?label=license&amp;style=flat-square" alt="Лицензия MIT"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?style=flat-square&amp;logo=windows" alt="Windows 10 и 11">
  <img src="https://img.shields.io/badge/python-3.10%E2%80%933.14-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white" alt="Python 3.10–3.14">
  <img src="https://img.shields.io/badge/recognition-100%25%20local-2EA44F?style=flat-square" alt="100% локальное распознавание">
  <img src="https://img.shields.io/badge/UI-English%20%7C%20Russian-8A2BE2?style=flat-square" alt="Интерфейс на английском и русском">
  <a href="https://vibeforma.pro/ru/"><img src="https://img.shields.io/badge/docs-vibeforma.pro-0A66C2?style=flat-square&amp;logo=astro&amp;logoColor=white" alt="Сайт документации"></a>
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <strong>Русский</strong> ·
  <a href="https://vibeforma.pro/ru/">Сайт</a> ·
  <a href="https://vibeforma.pro/ru/introduction/">Документация</a> ·
  <a href="https://vibeforma.pro/ru/comparison/">Сравнение</a> ·
  <a href="https://github.com/FormaMindPro/vibeforma/releases">Релизы</a> ·
  <a href="https://github.com/FormaMindPro/vibeforma/issues">Ошибки</a>
</p>

```powershell
# Установка VibeForma на Windows 10/11 одной командой
irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1 | iex
```

<p align="center">
  <sub>Нажмите <code>Ctrl+Alt+Space</code> в любом приложении, говорите и сделайте паузу — готовый текст встанет на место курсора.<br>
  <a href="https://vibeforma.pro/ru/"><strong>Открыть vibeforma.pro/ru →</strong></a> &nbsp;·&nbsp; <a href="#что-нового-в-v069"><strong>Что нового в v0.6.9 →</strong></a> &nbsp;·&nbsp; <a href="#vibeforma-против-hex-anomalycohex--и-альтернатив"><strong>Сравнение с Hex →</strong></a></sub>
</p>

---

## Почему VibeForma

- **100% локально и приватно.** Распознавание работает на вашем GPU или CPU — без облачного аккаунта, телеметрии и отправки звука наружу. Сеть используется только для загрузки моделей и необязательных проверок обновлений.
- **Русский в приоритете + 99 языков.** **GigaAM v4** (`v4_rnnt` / `v4_ctc`, быстрый русский и английский на CPU) и **Multilingual-v2** (21 язык) работают рядом с **faster-whisper** (~99 языков, CUDA float16 или CPU int8). Точное закрепление языка не даёт модели гадать и путать алфавит.
- **Удобство Windows без лишнего шума.** Вставка `Shift+Insert` не зависит от раскладки, проверка фокуса удерживает черновик в панели при смене окна, буфер восстанавливается, текст исключается из истории буфера Windows, есть high-DPI, трей и запись в «Параметры → Приложения».
- **Встречи без бота.** Локальная двухпотоковая запись микрофона (`Вы`) и системного звука (`Они`) через WASAPI loopback, портретная панель с двумя уровнями, поиск на RU/EN и экспорт Markdown, SRT или VTT — никаких календарных ботов в звонке.
- **Для ИИ-агентов и разработчиков.** CLI по именованному каналу, автономный `meetings_cli.py`, **8 MCP-инструментов** по stdio, OpenAI-совместимый HTTP API (`/v1`, `/whisper/v1`, `/gigaam/v1`), опциональный клиент постобработки **OpenCode V2** и слот внешнего ASR **VoiceStudio**.

---

## Что нового в v0.6.9

`v0.6.9` завершает глубокий аудит надёжности по безопасности, движкам, API, Встречам, интерфейсу и CI:

- **Проверенный установщик и обновлятель (`SHA256SUMS`).** Проверка релизного `install.ps1` по `SHA256SUMS`, запрет не-HTTPS редиректов, усиленный DACL именованного канала и экранирование путей в `uninstall.cmd`, исключение скопированных API-токенов из истории буфера Windows и удаление слов диктовки из логов ошибок `dictlearn`.
- **Надёжный внешний ASR VoiceStudio.** Исправлены запуск, инвалидация кэша при смене настроек и обработка `model=""` для `external_asr_url` — можно переиспользовать VoiceStudio (`http://127.0.0.1:3900`) без дубля весов Whisper.
- **Закреплённая маршрутизация `/gigaam/v1`.** `/gigaam/v1` всегда идёт в GigaAM независимо от активного движка диктовки и никогда молча не подменяется на Whisper.
- **Пакетный GigaAM с `inference_mode()`.** Декодирование работает под `torch.inference_mode()`, а хвосты короче 320 сэмплов фильтруются — длинные файлы идут быстрее и стабильнее.
- **Исправление `HoldHotkey` на русской раскладке.** Режим удержания надёжно работает на кириллической и других не-латинских раскладках; очистка `Recorder._q` исключает старые куски аудио.
- **WASAPI Встречи и устойчивое хранилище.** Убрано кросс-поточное закрытие WASAPI loopback, добавлена защита от битых JSON/JSONL и исправлен стемминг 3-буквенных корней в поиске по встречам.
- **64-битный Win32 ABI и полировка UI.** Исправлены 64-битные сигнатуры `winfx.py`, размер тулбара аннотаций, сбой меню обновления в трее, перехват `Ctrl+K` и границы high-DPI окон.
- **Усиленный CI `release.yml`.** Более строгие проверки в релизном пайплайне гарантируют проверяемую и воспроизводимую сборку каждого релиза.

Полная история — в [CHANGELOG.md](CHANGELOG.md) и на [vibeforma.pro/ru/changelog](https://vibeforma.pro/ru/changelog/).

---

## Все возможности кратко

| Область | Что вы получаете |
| --- | --- |
| **Диктовка и хоткеи** | Глобальный `Ctrl+Alt+Space` (переназначается), переключатель или удержание (работает на не-латинских раскладках), автостоп по VAD, непрерывный режим без лимита 120 с, отмена по `Esc`, пресеты качества `Обычный` / `Точный` / `Быстрый`. |
| Вставка | Вставка `Shift+Insert` без зависимости от раскладки в окно, которое было активно при нажатии хоткея. Если фокус сменился, текст ждёт в черновике панели с действиями «править», «копировать», «вставить» и «отменить». |
| **Скриншот + рисование (`CF_DIB`)** | Двухшаговый захват области или экрана на любом мониторе, перо, рамка, стрелка, нумерованные точки и `Ctrl+Z`. Прямая вставка через буфер `CF_DIB` без лишних PNG на диске (опциональное описание через OpenCode V2). |
| **Встречи без бота + портретная панель** | Опциональная локальная двухпотоковая запись (микрофон `Вы` + WASAPI loopback `Они`) с автопереподключением, приоритетом диктовки (`pause()`/`resume()`), плавающей портретной панелью (`348×560`), двумя измерителями уровня, локальными главами/резюме, экспортом MD/SRT/VTT и корзиной `_trash/`. |
| **Поиск + CLI + 8 MCP-инструментов** | Полнотекстовый поиск по встречам (точные фразы, префиксный стемминг RU/EN, нечёткий поиск, `--since`/`--from`/`--to`), автономный `meetings_cli.py`, CLI по именованному каналу и 8 stdio MCP-инструментов (3 транскрибации + 5 read-only для Встреч). |
| **Постобработка OpenCode Go и профили** | Опциональная loopback-интеграция с OpenCode V2 (`service.json`, приоритет `opencode-go`, пропуск коротких фраз `opencode_min_words`, голосовая команда переписывания, режим `agent_prompt`, локальный файл стиля, безопасный возврат исходника). Профили приложений задают свои термины и сниппеты под конкретное окно. |
| **Внешний ASR VoiceStudio** | Укажите `external_asr_url` на VoiceStudio (`http://127.0.0.1:3900`) или любой OpenAI-совместимый сервер, чтобы не дублировать модели и VRAM; `--external-asr-url` пропускает скачивание Whisper при установке. |
| **Два закреплённых канала HTTP API** | По умолчанию выключен, только `127.0.0.1` с токеном. Публикует `/v1` (активный движок), `/whisper/v1` (всегда Whisper) и `/gigaam/v1` (всегда GigaAM) с `/health`, `/capabilities`, `/v1/audio/transcriptions` и `/jobs`. |
| **Транскрибация файлов и папок** | Аудио и видео идут через тот же движок (`mp4`, `mkv`, `mov`, `webm`, `mp3`, `wav`, `m4a`, `m4b`, `ogg`, `flac`) с декодированием PyAV (без внешнего ffmpeg) в `TXT`, `JSON`, `SRT`, `VTT`. Рекурсивные пакеты папок зеркалируют структуру; файлы от 60 с идут пакетно с приоритетом диктовки. |
| **Словарь, сниппеты, история и статистика** | Термины в `hotwords` и замены по самому длинному совпадению, голосовые сниппеты, опциональная `history.jsonl` (100 последних диктовок) + `history_audio` (потолок 200 МиБ и перераспознавание одной записи), статистика только в цифрах. |
| **Безопасность и проверенные обновления** | Фоновая проверка раз в 2 ч (настраивается / отключается), проверка архивов и `install.ps1` по `SHA256SUMS`, только HTTPS-редиректы, `uninstall.cmd --remove-data` / `--keep-data` и диагностика `--doctor`. |

---

## Интерфейс v0.6.9 вживую

<table>
  <tr>
    <td align="center" width="38%">
      <img src="docs/screenshots/meeting-hud-ru.png" alt="Портретная панель Встреч VibeForma (индикаторы Я / Они, живой поиск, пауза/стоп, экспорт)" width="100%"><br>
      <sub><strong>Портретная панель Встреч</strong> — запись <code>Я</code> / <code>Они</code>, поиск, пауза, MD/SRT/Заметки</sub>
    </td>
    <td align="center" width="62%">
      <img src="docs/screenshots/annotate-editor-ru.png" alt="Редактор скриншотов и рисования VibeForma (перо, рамка, стрелка, точки, вставка CF_DIB)" width="100%"><br>
      <sub><strong>Редактор скриншотов и рисования</strong> — перо, рамка, стрелка, точки, вставка через <code>CF_DIB</code></sub>
    </td>
  </tr>
</table>

---

## VibeForma против Hex (`anomalyco/hex`) — и альтернатив

Мы с большим уважением относимся к **[Hex (`anomalyco/hex`)](https://github.com/anomalyco/hex)** от команды Anomaly (создателей **OpenCode**). Hex — быстрый и минималистичный open-source инструмент диктовки, а VibeForma разделяет его loopback-протокол OpenCode V2, поэтому оба естественно уживаются в одном рабочем процессе разработчика.

Честное сравнение по ключевым возможностям (снимок на **декабрь 2026 года** по публичным репозиториям и документации):

<p align="center">
  <img src="docs/vibeforma-vs-hex.jpg" alt="VibeForma и Hex — два локальных голосовых инструмента, связанных через OpenCode" width="100%">
</p>

| Возможность | VibeForma (v0.6.9) | Hex (`anomalyco/hex`) |
| --- | --- | --- |
| **Язык / рантайм** | Python 3.10–3.14 (`.venv`, исходный код, Tk UI) | Нативный Rust (без Electron) |
| **Платформы** | Windows 10/11 (x64, ARM64) | macOS, Windows, Linux |
| **Движки из коробки** | faster-whisper + GigaAM (v4 и Multilingual-v2) | Локальные модели (Whisper, Parakeet, Qwen3-ASR) |
| **Качество русской речи** | В приоритете: GigaAM v4 (`v4_rnnt`/`v4_ctc`) быстрый на CPU + закреплённый `ru` + RU UI/доки | Whisper / мультиязычные локальные модели; GigaAM нет |
| **Слот внешнего ASR (VoiceStudio)** | Да — пресет `external_asr_url` и флаг `--external-asr-url` | Нет встроенного пресета VoiceStudio |
| **Встречи без бота** | Да — двухпотоковый WASAPI-захват, портретная панель, главы, MD/SRT/VTT | Экспериментально (Labs: диаризация встреч) |
| **Скриншот + рисование** | Да — захват всех мониторов, перо/рамка/стрелка/точки, вставка `CF_DIB` | Экспериментально (Labs: аннотации экрана) |
| **Экосистема OpenCode** | Совместимый клиент (`service.json`, `/api/experimental/generate/text`, fail-open) | Родной продукт от Anomaly (авторов OpenCode) |
| **Локальный HTTP API и MCP** | Да — `/v1`, `/whisper/v1`, `/gigaam/v1` + 8 stdio MCP-инструментов | Фокус на диктовке; нет мульти-движкового HTTP/MCP |
| **CLI с поиском** | Да — `run.cmd` по именованному каналу + автономный `meetings_cli.py` | Минималистичный push-to-talk UX |
| **Проверенный установщик Windows** | Одна команда `install.ps1` с `SHA256SUMS` и записью в «Приложения» | Стандартные кроссплатформенные сборки |
| **Лицензия / цена** | Бесплатно, MIT | Бесплатно, MIT |

- **Выбирайте Hex, если…** нужна лёгкая нативная утилита на Rust сразу под **macOS, Windows и Linux**, или родной компаньон от команды OpenCode.
- **Выбирайте VibeForma, если…** вы работаете на **Windows** и нужны **GigaAM для русской речи** рядом с Whisper, **Встречи без бота** с панелью и поиском, **скриншоты с рисованием**, **пакетная транскрибация файлов/папок**, переиспользование **VoiceStudio** или **локальный HTTP API + MCP** для ИИ-агентов.
- **Используйте вместе через OpenCode:** VibeForma поддерживает тот же loopback-контракт OpenCode V2 (`service.json` + `/api/experimental/generate/text`), что и Hex — если у вас уже запущен OpenCode, VibeForma может пропускать черновики через него для умной очистки и переписывания (и безопасно возвращает исходный текст, если OpenCode остановлен).

### Другие альтернативы кратко

| Продукт | Тип | Платформы | Локальный ASR | Диктовка | Файлы | RU UI / доки | Цена / код |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **VibeForma** | Диктовка, встречи и файлы | Windows 10/11 | faster-whisper, GigaAM | Да | Да + папки | Да / Да | Бесплатно, MIT |
| **Hex** | Диктовка | macOS, Windows, Linux | Whisper, Parakeet, Qwen3-ASR | Да | Нет | н/д | Бесплатно, MIT |
| **Handy** | Локальная диктовка | Windows, macOS, Linux | Whisper | Да | н/д | н/д | Бесплатно, OSS |
| **Buzz** | Транскрибация | Windows, macOS, Linux | Whisper | Нет | Да | н/д | Бесплатно, OSS |
| **Whispering** | Локальная / API транскрибация | Windows, macOS, Linux | Да или провайдер | Да | Да | н/д | Бесплатно, OSS |
| **Superwhisper** | Коммерческая диктовка | macOS, Windows, iOS, Android | Локально и облако | Да | Да | н/д | Подписка |
| **Wispr Flow** | Коммерческая диктовка | macOS, Windows, iOS, Android | н/д | Да | н/д | н/д | Подписка |
| **Descript** | Монтаж аудио/видео | macOS, Windows | н/д | Нет | Да | н/д | Подписка |

<sub>**н/д** — публичного подтверждения в указанных источниках на дату снимка не найдено. Полное сравнение с источниками: [vibeforma.pro/ru/comparison](https://vibeforma.pro/ru/comparison/).</sub>

---

## Быстрый старт

**Требования:** Windows 10 (сборка 1809+) или Windows 11 (x64 / ARM64), **Python 3.10–3.14** в `PATH` (для опционального GigaAM на CPU нужен Python 3.11+; рекомендуется 3.12+) и **`модель + 6 ГБ`** свободного места на диске.

В **PowerShell**:

```powershell
irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1 | iex
```

Из `cmd.exe`:

```bat
powershell -c "irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1 | iex"
```

Бутстрап сверяет архив релиза и `install.ps1` с `SHA256SUMS`, создаёт изолированный `.venv` в `%LOCALAPPDATA%\VibeForma` (или в вашей папке `-Target`), ставит зависимости, добавляет ярлыки и запись в «Параметры → Приложения» и запускает сервис.

**Частые параметры:**

```powershell
# Выбрать модель и не запускать автоматически
iex "& { $(irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1) } -Model large-v3-turbo -NoRun"

# Своя папка и режим только CPU
iex "& { $(irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1) } -Target D:\VibeForma -Cpu"
```

**Переиспользовать VoiceStudio (не скачивать веса Whisper):**

```bat
install.cmd --external-asr-url http://127.0.0.1:3900
```

Другие флаги установщика: `--model <имя>`, `--models <id>`, `--input-device <имя>`, `--language <код>`, `--target <папка>`, `--cpu`, `--dry-run`, `--no-run`, `--log <файл>`.

**Первый запуск:** мастер из трёх шагов выберет язык интерфейса/распознавания, проверит микрофон (без вставки текста) и запишет горячую клавишу. Повторно открывается из **Трей → Помощник настройки…**.

**Обновление и удаление:** сервис проверяет релизы GitHub каждые 2 ч и обновляется в один клик с сохранением моделей, словаря, истории и `config.json`. Удаление — через **«Параметры → Приложения»** или `uninstall.cmd --remove-data` / `--keep-data`.

---

## Для разработчиков и ИИ-агентов

### CLI по именованному каналу и автономный CLI Встреч

Работает с запущенным сервисом через `\\.\pipe\VibeForma-<user>` (открытый порт не нужен):

```powershell
run.cmd --toggle
run.cmd --status
run.cmd --transcribe "D:\video\talk.mp4" --lang ru --format srt --json
run.cmd --transcribe-folder "D:\media" --recursive --out "D:\out" --format all
run.cmd --doctor
```

Поиск и экспорт сохранённых Встреч **без запуска сервиса**:

```powershell
.venv\Scripts\python.exe app\meetings_cli.py list
.venv\Scripts\python.exe app\meetings_cli.py search "бюджет" --since 2026-11-01 --json
.venv\Scripts\python.exe app\meetings_cli.py export <meeting_id> --format md
```

### 8 MCP-инструментов (stdio)

Подключите любой MCP-клиент к `%LOCALAPPDATA%\VibeForma\mcp.cmd`:

```json
{
  "mcpServers": {
    "vibeforma": {
      "command": "C:\\Users\\<вы>\\AppData\\Local\\VibeForma\\mcp.cmd"
    }
  }
}
```

- **Транскрибация (нужен включённый локальный HTTP API):** `vibeforma_capabilities`, `vibeforma_transcribe_file`, `vibeforma_job_status`.
- **Встречи (офлайн-безопасные, read-only, читают напрямую с диска):** `vibeforma_meetings_list`, `vibeforma_meeting_search`, `vibeforma_meeting_transcript`, `vibeforma_meeting_notes`, `vibeforma_meeting_chapters`.

### OpenAI-совместимый HTTP API и `location.json`

По умолчанию выключен. Включается в **Настройки → Подключение**. Один loopback-слушатель (`127.0.0.1`) с заголовком `X-VibeForma-Token` публикует три входа:

- `http://127.0.0.1:<port>/v1` — активный движок диктовки из настроек
- `http://127.0.0.1:<port>/whisper/v1` — закреплён за **Whisper**
- `http://127.0.0.1:<port>/gigaam/v1` — закреплён за **GigaAM**

Маршруты каждого входа: `GET /health`, `GET /capabilities`, `POST /v1/audio/transcriptions` и `POST/GET/DELETE /jobs`. Обнаружение публикуется без секретов в `%LOCALAPPDATA%\VibeForma\location.json` (`schema: 2`, `base_url`, `active_engine`, `active_model`, `engines[]`, `pipe`, `launcher`). При нескольких экземплярах создаются sidecar-файлы `location.<pid>.json` без перезаписи основного.

**Stdin-хук:** укажите `hook_command` в **Настройки → Система**, чтобы передавать распознанный текст в UTF-8 на stdin любой команды без shell (таймаут 1–30 с).

---

## Приватность и безопасность

- **Без аккаунтов, телеметрии и облачного аудио.** Звук остаётся на вашей машине. Сеть нужна только для скачивания моделей (Hugging Face / CDN GigaAM), необязательных проверок релизов GitHub (каждые 2 ч) и проверок ревизий моделей на `huggingface.co` (каждые 24 ч).
- **Проверенные обновления и загрузки.** `install.ps1` и архивы релизов сверяются с `SHA256SUMS`; не-HTTPS редиректы заблокированы.
- **Гигиена буфера обмена и секретов.** Продиктованный текст и скопированные API-токены исключаются из истории буфера Windows и облачной синхронизации. Прежний буфер возвращается через 1 с.
- **Чистые локальные логи.** Ротация в `logs\` (5 × 1 МБ) без текста диктовки, заголовков окон и слов ошибок `dictlearn`.
- **Архив только по желанию.** `history.jsonl` (последние 100 записей) и `history_audio\` (лимит 200 МиБ) выключены по умолчанию; отключение истории удаляет оба. В `Documents\VibeForma\Recordings\` хранятся ваши WAV/TXT/SRT системного звука.

---

## Документация и сообщество

- **Сайт и документация:** [vibeforma.pro/ru](https://vibeforma.pro/ru/) · [English site](https://vibeforma.pro) · [О программе](https://vibeforma.pro/ru/introduction/) · [Установка](https://vibeforma.pro/ru/installation/) · [Сравнение](https://vibeforma.pro/ru/comparison/) · [Обновления](https://vibeforma.pro/ru/updates/) · [Диагностика](https://vibeforma.pro/ru/troubleshooting/) · [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) (EN)
- **Сообщество:** [Релизы](https://github.com/FormaMindPro/vibeforma/releases) · [Ошибки](https://github.com/FormaMindPro/vibeforma/issues) · [Обсуждения](https://github.com/FormaMindPro/vibeforma/discussions) · [Сообщество FormaMind](https://formamind.pro/community/)
- **Текст не вставился после диктовки** — если активное окно сменилось во время речи, текст ждёт в черновике панели с действиями «вставить», «копировать» и «отменить».

## Структура репозитория

<details>
<summary><strong>Файлы и модули (v0.6.9)</strong></summary>

```text
app/
  main.py                 точка входа, переэкспортирует пакет vibeforma
  vibeforma/              ядро сервиса: app.py, service.py, http_api.py, api_engines.py,
                          mcp_server.py, pipe.py, updates.py, model_updates.py, selftest.py
  audio.py                захват 16 кГц, кэшированный FIR-ресемплер, Silero VAD, превью
  asr.py                  движок faster-whisper (offline-first, смена модели, батчинг)
  asr_gigaam.py           движок диктовки GigaAM (стриминг в памяти, пословные таймкоды)
  gigaam_files.py         файловая транскрибация GigaAM (VAD-интервалы, inference_mode)
  external_asr.py         клиент внешнего OpenAI-совместимого ASR (пресет VoiceStudio)
  opencode_client.py      опциональная постобработка через loopback OpenCode V2
  annotate.py             захват всех мониторов, редактор рисования, вставка CF_DIB
  meetings.py             локальное двухпотоковое хранилище Встреч, экспорт, _trash
  meetings_cli.py         автономный CLI Встреч (list/show/chapters/search/export)
  meetings_ui.py          вкладка «Встречи» в настройках (tkinter)
  meeting_capture.py      живой двухпотоковый захват микрофона и WASAPI loopback
  meeting_hud.py          портретная плавающая панель Встреч (348x560)
  meeting_notes.py        локальные главы/резюме + опциональный писатель OpenCode V2
  meeting_search.py       полнотекстовый поиск Встреч (фразы, стемминг RU/EN, нечёткий)
  engine_catalog.py       проверка наличия движков, выбор и причины отката
  model_catalog.py        модели, размеры и умолчания Whisper и GigaAM
  model_store.py          правило диска: одна модель на движок, две всего
  model_files.py          URL и хеши чекпоинтов GigaAM (stdlib)
  gigaam/                 вложенный пакет GigaAM (MIT, 13 модулей)
  file_jobs.py            очередь файлов с приоритетом диктовки, паузой и отменой
  transcript.py           декодирование PyAV и вывод TXT/JSON/SRT/VTT
  insert.py               вставка Shift+Insert без зависимости от раскладки, возврат буфера
  hotkey.py               глобальный хоткей (удержание/переключатель на любой раскладке)
  hud.py                  панель мониторинга (tkinter, свой поток)
  settings_window.py      настройки на 11 вкладок с быстрым переходом Ctrl+K
  window_layout.py        общая геометрия и размещение окон на мониторах
  winfx.py                64-битные хелперы Win32 (DPI, скругление, оформление)
  tray.py                 иконка и меню в трее (pystray)
  doctor.py               встроенная диагностика (--doctor)
  config.py               config.json, умолчания, поиск устройства, CUDA bootstrap
  i18n.py                 загрузчик локализации (locales/*.json)
  locales/                en.json, ru.json
  assets/                 icon.png, icon.ico
  requirements*.txt       базовые, CUDA и GigaAM (CPU-индекс, с хешами) зависимости
  mcp.cmd                 запускатель MCP stdio-сервера
  run.cmd                 запускатель сервиса и CLI
  uninstall.cmd / .py     удалятор (ярлыки, запись «Приложения», --remove-data/--keep-data)
install.cmd / .ps1 / .py  бутстрап одной командой и точка входа установщика
install_core.py           транзакция, проверки и оркестрация установки
install_env.py            пробы окружения (Windows, Python, GPU, диск)
install_steps.py          шаги venv, зависимостей, моделей и ярлыков
install_system.py         реестр Windows, ярлыки и запись в «Приложения»
```

</details>

## Разработка и лицензия

Тесты запускаются офлайн без модели и GPU:

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python tools\ruff_gate.py
```

Репозиторий ведётся на английском вне ресурсов локализации (`app/locales/*.json`, русских строк установщика, промптов ru/uk ASR и `README.ru.md`); правило проверяет `tests/test_english_only.py`.

**Лицензия:** [MIT](LICENSE).

<p align="center"><sub>Сделано в <a href="https://formamind.pro">FormaMind</a>. Говорите на Windows — чистый текст появляется прямо у курсора.</sub></p>
