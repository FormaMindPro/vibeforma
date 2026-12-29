<p align="center">
  <a href="https://vibeforma.pro">
    <img src="docs/screenshots/readme-hero-en.png" alt="VibeForma — local voice dictation, meetings, and file transcription for Windows" width="100%">
  </a>
</p>

<h1 align="center">VibeForma</h1>

<p align="center">
  <strong>Speak on Windows — clean text lands right at your cursor.</strong><br>
  Local, Russian-first, free &amp; MIT. No cloud, no account, no telemetry.
</p>

<p align="center">
  <a href="https://github.com/FormaMindPro/vibeforma/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/FormaMindPro/vibeforma/ci.yml?branch=main&amp;label=CI&amp;style=flat-square" alt="CI"></a>
  <a href="https://github.com/FormaMindPro/vibeforma/releases"><img src="https://img.shields.io/github/v/release/FormaMindPro/vibeforma?label=release&amp;style=flat-square" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/FormaMindPro/vibeforma?label=license&amp;style=flat-square" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?style=flat-square&amp;logo=windows" alt="Windows 10 and 11">
  <img src="https://img.shields.io/badge/python-3.10%E2%80%933.14-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white" alt="Python 3.10 to 3.14">
  <img src="https://img.shields.io/badge/recognition-100%25%20local-2EA44F?style=flat-square" alt="100% local recognition">
  <img src="https://img.shields.io/badge/UI-English%20%7C%20Russian-8A2BE2?style=flat-square" alt="English and Russian interface">
  <a href="https://vibeforma.pro"><img src="https://img.shields.io/badge/docs-vibeforma.pro-0A66C2?style=flat-square&amp;logo=astro&amp;logoColor=white" alt="Documentation site"></a>
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.ru.md">Russian</a> ·
  <a href="https://vibeforma.pro">Website</a> ·
  <a href="https://vibeforma.pro/introduction/">Docs</a> ·
  <a href="https://vibeforma.pro/comparison/">Comparison</a> ·
  <a href="https://github.com/FormaMindPro/vibeforma/releases">Releases</a> ·
  <a href="https://github.com/FormaMindPro/vibeforma/issues">Issues</a>
</p>

```powershell
# Install VibeForma on Windows 10/11 in one command
irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1 | iex
```

<p align="center">
  <sub>Press <code>Ctrl+Alt+Space</code> in any app, speak, pause — clean text appears where your cursor is.<br>
  <a href="https://vibeforma.pro"><strong>Explore vibeforma.pro →</strong></a> &nbsp;·&nbsp; <a href="#whats-new-in-v076"><strong>What's new in v0.7.6 →</strong></a> &nbsp;·&nbsp; <a href="#vibeforma-vs-hex-anomalycohex--and-alternatives"><strong>Compare with Hex →</strong></a></sub>
</p>

---

## Why VibeForma

- **100% local & private.** Speech recognition runs on your GPU or CPU with zero cloud accounts, zero telemetry, and no audio leaving your machine. The network is touched only to download models and run optional update checks.
- **Three local engines: GigaAM, Whisper, and TinyASR (Telegram).** Run **GigaAM v4** (`v4_rnnt` / `v4_ctc`, CPU-fast Russian & English) or **Multilingual-v2** (21 languages), **faster-whisper** (~99 languages, CUDA float16 or CPU int8), and ultra-lightweight **TinyASR** (INT4 Zipformer, ~32 MiB `en-ru-uk` pack, ~100× realtime on CPU with no PyTorch or CUDA). Exact language pinning stops models from randomly guessing the wrong script.
- **Zero-clutter Windows ergonomics.** Layout-independent `Shift+Insert` paste, focus-change protection (draft waits in the panel instead of pasting into the wrong window), clipboard restore, Windows Clipboard History exclusion, high-DPI UI, tray icon, and a Settings > Apps entry.
- **Meetings without a bot.** Capture your mic (`You`) and system audio (`Them`) locally via WASAPI loopback, monitor live dual meters in the portrait Meetings HUD, search transcripts in RU/EN, and export Markdown, SRT, or VTT — no calendar bot invited to the call.
- **Built for AI agents & developers.** Ships with a unified `vibeforma.cmd` CLI, named-pipe control, standalone `meetings_cli.py`, **8 MCP tools** over stdio, OpenAI-compatible HTTP endpoints (`/v1`, `/whisper/v1`, `/gigaam/v1`, `/tinyasr/v1`), an optional **OpenCode V2** post-ASR rewrite client (with one-click tray toggle), custom `stdin -> stdout` text transforms, and a **VoiceStudio** external ASR slot.

---

## What's new in v0.7.6

- **Meet TinyASR (Telegram) — your new instant local engine.** Speak, let go of the hotkey, and watch clean, punctuated text land at your cursor in **~0.10 s** — no GPU, no PyTorch, no gigabyte downloads. The `en-ru-uk` pack weighs just **31.9 MiB**, wakes up in **0.15 s**, runs up to **~100× realtime on a regular CPU**, and even handles mixed Russian + English speech smoothly.
- **Automatic paragraphs for long thoughts (`tinypar`).** Long dictations and file transcriptions now split naturally into readable paragraphs using TinyASR's tiny 700 KB paragraph model — downloaded automatically right next to the voice pack.
- **One-click OpenCode switch in the tray.** Want instant raw speed for quick messages, or polished LLM cleanup for emails and specs? Toggle **OpenCode post-processing** straight from the system tray without digging into Settings.
- **Built-in `?` help right next to TinyASR.** One click opens the TinyASR guide and pack reference on [vibeforma.pro/models/#tinyasr](https://vibeforma.pro/models/#tinyasr).

### Earlier in v0.7.4

- **Copy a screenshot with or without the mic.** The annotation editor toolbar now offers **✓ Copy** (`Enter`) to paste the screenshot directly without starting a recording (or leave it in the clipboard if focus moved) and **🎤 With mic** (`Ctrl+Enter`) for the screenshot + voice dictation flow.
- **No leaked screenshot after cancel or silence.** Pressing `Esc` or finishing with no speech clears the pending capture so it never attaches to the next dictation.

### Earlier in v0.7.3

`v0.7.3` hardens the 0.7 line on top of the new dark Settings, live system telemetry, one-click engine switching and a draggable screenshot editor (v0.7.1 and v0.7.2):

- **No more silent hangs.** A failed model download, a stalled mirror, a broken status check or a damaged `config.json` now end in a visible message (an unreadable config is copied to `config.json.corrupt` first).
- **Safer defaults.** Bare keys can no longer be a global hotkey, screenshot clean-up only touches its own captures, turning history off asks first, and multi-format file jobs write all files or none.
- **Voice commands in sync.** "Format this as a prompt" is a documented direct prompt trigger (with its Russian counterpart), and the help lists exactly what the recognizer accepts in each language.

**Introduced in v0.7.0:**

`v0.7.0` turned VibeForma into a more scriptable, navigable, and visually cohesive Windows voice workspace:

- **Unified CLI (`app/vibeforma.cmd`).** Adds a single launcher entrypoint supporting `--start`, `--stop`, and `meetings list|show|chapters|search|export|start|pause|resume|stop|status` alongside the existing pipe and file-transcription flags.
- **Custom `stdin -> stdout` text transforms.** Run any local filter globally or per app profile with `VF_PROCESS`, `VF_WINDOW`, `VF_LANG`, and `VF_ENGINE` passed in the environment and safe fallback to the original text on failure.
- **Strict 1:1 EN/RU voice commands & prompt triggers.** Balances trigger parity (`4+4` generic, `6+6` prompt, `5+5` self-corrections, `4+4` list families, `6+6` presets) and adds a dedicated **Voice commands** tab with an `actions` editor.
- **Local JSONL phrase archive & richer Statistics.** Opt-in JSONL archive (`monthly`/`single`, `30d`/`90d`/`365d`/`forever` retention, `raw_text`, `MD`/`TXT`/`CSV` export) plus Statistics `30d`/`90d`/`All` views, **Open `stats.json`**, and **Export CSV**.
- **Inline help & grouped Settings sidebar.** Adds 48 inline `?` online-help links pointing dynamically to RU/EN pages on `vibeforma.pro` and organizes all 12 Settings tabs into a grouped 4-block sidebar.
- **Redesigned annotation overlay & one-click window capture.** Refreshes the drawing overlay (`2/4/7 px` strokes, round swatches, pill buttons, shortcut strip) and adds **one-click window capture** via `DWMWA_EXTENDED_FRAME_BOUNDS`.
- **Polished Meetings HUD & new app icon.** Upgrades the translucent Meetings HUD (`Segoe UI`, `?` help button, `5 px` scrollbar, bordered bottom pills) and introduces a new orbital app and tray icon.

See [CHANGELOG.md](CHANGELOG.md) or [vibeforma.pro/changelog](https://vibeforma.pro/changelog/) for the full release history.

---

## All features at a glance

| Area | What you get |
| --- | --- |
| **Dictation & hotkeys** | Global `Ctrl+Alt+Space` (remappable), toggle or hold-to-talk (works on non-Latin layouts), VAD auto-stop, continuous mode without a 120 s cut, `Esc` cancel, `Normal` / `Accurate` / `Fast` quality presets. |
| Insertion | Layout-independent `Shift+Insert` into the window focused at the hotkey. If focus changed while you spoke, the text waits in the panel draft with Edit, Copy, Insert, and Cancel actions. |
| **Screenshot + drawing (`CF_DIB`)** | 2-step multi-monitor region, full-screen, or one-click window capture (`DWMWA_EXTENDED_FRAME_BOUNDS`) with `2/4/7 px` pen, box, arrow, numbered pointers, shortcut strip, and `Ctrl+Z`. Pastes directly via Windows `CF_DIB` clipboard with zero leftover PNG files (optional OpenCode V2 vision summary). |
| **Meetings without a bot + Portrait HUD** | Opt-in dual-stream local recording (mic `You` + WASAPI loopback `Them`) with automatic reconnect, dictation priority (`pause()`/`resume()`), translucent topmost portrait panel (`348×560`, `Segoe UI`, `?` help, `5 px` scrollbar, bordered bottom pills), live dual audio meters, heuristic chapters/summary, Markdown/SRT/VTT exports, and `_trash/` retention. |
| **Search + CLI + 8 MCP tools** | Full-text meeting search (exact phrase, RU/EN prefix stemming, fuzzy match, `--since`/`--from`/`--to`), unified `app/vibeforma.cmd` CLI (`--start`/`--stop`/`meetings`), standalone `meetings_cli.py`, and 8 stdio MCP tools (3 transcription + 5 offline-safe read-only Meetings tools). |
| **OpenCode Go, voice commands & transforms** | Opt-in loopback integration with OpenCode V2 (`service.json`, `opencode-go` priority, `opencode_min_words`, local style guide, fail-open). Strict 1:1 EN/RU voice commands & direct prompt triggers with a **Voice commands** tab and `actions` editor, plus global/per-app `stdin -> stdout` text transforms (`VF_PROCESS`/`VF_WINDOW`/`VF_LANG`/`VF_ENGINE`, safe fallback). |
| **VoiceStudio external ASR** | Point `external_asr_url` at VoiceStudio (`http://127.0.0.1:3900`) or any OpenAI-compatible ASR server to share models and VRAM; `--external-asr-url` skips downloading local Whisper weights during install. |
| **Two pinned HTTP API channels** | Off by default, loopback-only (`127.0.0.1`) with token auth. Exposes `/v1` (active engine), `/whisper/v1` (always Whisper), and `/gigaam/v1` (always GigaAM) with `/health`, `/capabilities`, `/v1/audio/transcriptions`, and `/jobs`. |
| **File & folder batch transcription** | Audio and video files go through the same engine (`mp4`, `mkv`, `mov`, `webm`, `mp3`, `wav`, `m4a`, `m4b`, `ogg`, `flac`) via PyAV (no external ffmpeg) into `TXT`, `JSON`, `SRT`, or `VTT`. Recursive folder batches mirror the directory tree; files >= 60 s run batched with dictation priority. |
| **Dictionary, archive & stats** | Terms fed into `hotwords` and longest-match replacements, spoken snippet expansions, opt-in `history.jsonl` (last 100 takes) + `history_audio` (200 MiB cap), local JSONL phrase archive (`monthly`/`single`, `30d`/`90d`/`365d`/`forever`, `raw_text`, `MD`/`TXT`/`CSV` export), and Statistics (`30d`/`90d`/`All`, Open `stats.json`, Export CSV). |
| **Security & verified updates** | Background checks every 2 h (configurable / disableable), `SHA256SUMS` verification for archives and `install.ps1`, HTTPS-only redirects, `uninstall.cmd --remove-data` / `--keep-data`, and built-in `--doctor` diagnostics. |

---

## Interface at a glance (v0.7.3)

<table>
  <tr>
    <td align="center" width="18%">
      <img src="docs/screenshots/meeting-hud-en.png" alt="VibeForma translucent portrait Meetings HUD (You / Them dual meters, live search, pause/stop, bordered export pills)" width="100%"><br>
      <sub><strong>Meetings HUD</strong> — dual <code>You</code> / <code>Them</code> capture, search, <code>?</code> help, MD/SRT/Notes</sub>
    </td>
    <td align="center" width="40%">
      <img src="docs/screenshots/settings-commands-en.png" alt="VibeForma Settings Voice commands tab with grouped 4-block sidebar, inline help links, and 1:1 EN/RU trigger editor" width="100%"><br>
      <sub><strong>Voice commands &amp; 12-tab Settings</strong> — grouped 4-block sidebar, 48 inline <code>?</code> links, <code>actions</code> editor</sub>
    </td>
    <td align="center" width="42%">
      <img src="docs/screenshots/annotate-editor-en.png" alt="VibeForma redesigned annotation overlay (2/4/7 px strokes, round swatches, pill buttons, shortcut strip, one-click window capture)" width="100%"><br>
      <sub><strong>Screenshot + Draw Overlay</strong> — one-click window capture, <code>2/4/7 px</code> pen, swatches, <code>CF_DIB</code> paste</sub>
    </td>
  </tr>
</table>

---

## VibeForma vs Hex (`anomalyco/hex`) — and alternatives

We have huge respect for **[Hex (`anomalyco/hex`)](https://github.com/anomalyco/hex)** from Anomaly (the team behind **OpenCode**). Hex is a fast, minimal, open-source dictation tool, and VibeForma shares its OpenCode V2 loopback protocol so both fit naturally into the same developer workflow.

Here is an honest, side-by-side look at how they differ (snapshot date: **December 2026**; based on public repositories and documentation):

<p align="center">
  <img src="docs/vibeforma-vs-hex.jpg" alt="VibeForma and Hex — two local-first voice tools linked through OpenCode" width="100%">
</p>

| Capability | VibeForma (v0.7.3) | Hex (`anomalyco/hex`) |
| --- | --- | --- |
| **Language / Runtime** | Python 3.10–3.14 (`.venv`, source copy, Tk UI) | Native Rust (no Electron) |
| **Platforms** | Windows 10/11 (x64, ARM64) | macOS, Windows, Linux |
| **Speech engines out of the box** | faster-whisper + GigaAM (v4 & Multilingual-v2) | Local models (Whisper, Parakeet, Qwen3-ASR) |
| **Russian speech quality** | First-class: GigaAM v4 (`v4_rnnt`/`v4_ctc`) CPU-fast + pinned `ru` + RU UI & docs | Whisper / multilingual local models; no GigaAM |
| **External ASR slot (VoiceStudio)** | Yes — `external_asr_url` preset + `--external-asr-url` install flag | Not a built-in VoiceStudio preset |
| **Meetings without a bot** | Yes — dual-stream WASAPI capture, Portrait HUD, chapters, MD/SRT/VTT | Experimental (Labs speaker diarization) |
| **Screenshot + draw paste** | Yes — multi-monitor region & one-click window capture, `2/4/7 px` pen/box/arrow/points, direct `CF_DIB` paste | Experimental (Labs screen annotations) |
| **OpenCode ecosystem** | Compatible consumer (`service.json`, `/api/experimental/generate/text`, fail-open) | First-party from Anomaly (creators of OpenCode) |
| **Local HTTP API & MCP** | Yes — `/v1`, `/whisper/v1`, `/gigaam/v1` + 8 stdio MCP tools | Dictation-first; no pinned multi-engine HTTP/MCP server |
| **Searchable CLI** | Yes — unified `app/vibeforma.cmd` CLI + standalone `meetings_cli.py` | Minimal push-to-talk UX |
| **Verified Windows installer** | One-line `install.ps1` with `SHA256SUMS` check & Settings > Apps entry | Standard cross-platform builds |
| **License / Price** | Free, MIT | Free, MIT |

- **Pick Hex if…** you want a lightweight native Rust dictation utility across **macOS, Windows, and Linux**, or you want the first-party companion built directly by the OpenCode team.
- **Pick VibeForma if…** you live on **Windows** and want **Russian-first GigaAM** alongside Whisper, bot-free **Meetings** with a HUD and search, **screenshot + drawing** paste, **batch file/folder transcription**, **VoiceStudio** model reuse, or a **local HTTP API + MCP server** for AI agents.
- **Use them together via OpenCode:** VibeForma speaks the same OpenCode V2 loopback contract (`service.json` + `/api/experimental/generate/text`) as Hex, so if you already run OpenCode locally, VibeForma can route dictated drafts through it for smart cleanup and rewrites — fail-open if OpenCode is stopped.

### Other alternatives at a glance

| Product | Type | Platforms | Local ASR | Dictation | Files | RU UI / Docs | Price / Source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **VibeForma** | Dictation, meetings & files | Windows 10/11 | faster-whisper, GigaAM | Yes | Yes + folders | Yes / Yes | Free, MIT |
| **Hex** | Dictation | macOS, Windows, Linux | Whisper, Parakeet, Qwen3-ASR | Yes | No | n/v | Free, MIT |
| **Handy** | Local dictation | Windows, macOS, Linux | Whisper | Yes | n/v | n/v | Free, OSS |
| **Buzz** | Local transcription | Windows, macOS, Linux | Whisper | No | Yes | n/v | Free, OSS |
| **Whispering** | Local / API transcription | Windows, macOS, Linux | Yes or provider | Yes | Yes | n/v | Free, OSS |
| **Superwhisper** | Commercial dictation | macOS, Windows, iOS, Android | Local & cloud | Yes | Yes | n/v | Subscription |
| **Wispr Flow** | Commercial dictation | macOS, Windows, iOS, Android | n/v | Yes | n/v | n/v | Subscription |
| **Descript** | Audio/video editing | macOS, Windows | n/v | No | Yes | n/v | Subscription |

<sub>**n/v** = not publicly confirmed in listed sources at snapshot date. Full comparison with sources: [vibeforma.pro/comparison](https://vibeforma.pro/comparison/).</sub>

---

## Quick start

**Requirements:** Windows 10 (build 1809+) or Windows 11 (x64 / ARM64), **Python 3.10–3.14** on `PATH` (Python 3.11+ required for optional GigaAM CPU torch wheels; 3.12+ recommended), and **`model + 6 GB`** free disk space.

Run in **PowerShell**:

```powershell
irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1 | iex
```

From `cmd.exe`:

```bat
powershell -c "irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1 | iex"
```

The bootstrap verifies the release zip and `install.ps1` against `SHA256SUMS`, creates an isolated `.venv` in `%LOCALAPPDATA%\VibeForma` (or any `-Target` folder you choose), installs dependencies, registers shortcuts + Settings > Apps, and launches the service.

**Common options:**

```powershell
# Choose a model and skip auto-launch
iex "& { $(irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1) } -Model large-v3-turbo -NoRun"

# Custom folder and CPU-only mode
iex "& { $(irm https://github.com/FormaMindPro/vibeforma/releases/latest/download/install.ps1) } -Target D:\VibeForma -Cpu"
```

**Reuse VoiceStudio (skip downloading Whisper weights):**

```bat
install.cmd --external-asr-url http://127.0.0.1:3900
```

Other installer flags: `--model <name>`, `--models <ids>`, `--input-device <name>`, `--language <code>`, `--target <folder>`, `--cpu`, `--dry-run`, `--no-run`, `--log <file>`.

**First run:** A 3-step setup wizard picks your UI/recognition language, tests your microphone (nothing is pasted), and records your hotkey. Reopen it anytime from **Tray → Setup wizard…**.

**Updating & uninstall:** The app checks GitHub releases every 2 h and updates in one click while keeping your models, dictionary, history, and `config.json`. To uninstall, use **Settings > Apps** or run `uninstall.cmd --remove-data` / `--keep-data`.

---

## For developers & AI agents

### Unified CLI, named pipe & standalone Meetings CLI

Use `app/vibeforma.cmd` as a single entrypoint for service lifecycle, dictation, transcription, and Meetings over `\\.\pipe\VibeForma-<user>` (no open port required):

```powershell
app\vibeforma.cmd --start
app\vibeforma.cmd --status
app\vibeforma.cmd meetings start
app\vibeforma.cmd meetings search "budget" --since 2026-11-01 --json
app\vibeforma.cmd meetings export <meeting_id> --format md
app\vibeforma.cmd --stop
```

`run.cmd` and the standalone `meetings_cli.py` remain available for direct scripting and offline access:

```powershell
run.cmd --toggle
run.cmd --transcribe "D:\video\talk.mp4" --lang ru --format srt --json
run.cmd --transcribe-folder "D:\media" --recursive --out "D:\out" --format all
run.cmd --doctor
.venv\Scripts\python.exe app\meetings_cli.py list
```

### 8 MCP tools (stdio)

Point any MCP client at `%LOCALAPPDATA%\VibeForma\mcp.cmd`:

```json
{
  "mcpServers": {
    "vibeforma": {
      "command": "C:\\Users\\<you>\\AppData\\Local\\VibeForma\\mcp.cmd"
    }
  }
}
```

- **Transcription (require local HTTP API on):** `vibeforma_capabilities`, `vibeforma_transcribe_file`, `vibeforma_job_status`.
- **Meetings (offline-safe, read-only, read directly from disk):** `vibeforma_meetings_list`, `vibeforma_meeting_search`, `vibeforma_meeting_transcript`, `vibeforma_meeting_notes`, `vibeforma_meeting_chapters`.

### OpenAI-compatible HTTP API & `location.json`

Off by default. Enable it in **Settings → Connection**. One loopback listener (`127.0.0.1`) protected by `X-VibeForma-Token` publishes three entries:

- `http://127.0.0.1:<port>/v1` — active dictation engine from settings
- `http://127.0.0.1:<port>/whisper/v1` — pinned to **Whisper**
- `http://127.0.0.1:<port>/gigaam/v1` — pinned to **GigaAM**

Routes on every entry: `GET /health`, `GET /capabilities`, `POST /v1/audio/transcriptions`, and `POST/GET/DELETE /jobs`. Discovery is published without secrets in `%LOCALAPPDATA%\VibeForma\location.json` (`schema: 2`, `base_url`, `active_engine`, `active_model`, `engines[]`, `pipe`, `launcher`). Multi-instance launches publish `location.<pid>.json` sidecars without overwriting the primary file.

**Custom text transforms:** Configure a global or per-app `stdin -> stdout` transform command to rewrite recognized UTF-8 text without a shell (`VF_PROCESS`, `VF_WINDOW`, `VF_LANG`, `VF_ENGINE` env vars; safe fallback on error). See **Settings → System** for `hook_command` (1–30 s timeout).

---

## Privacy & security

- **No accounts, no telemetry, no cloud audio.** Audio stays on your machine. The network is used only for model downloads (Hugging Face / GigaAM CDN), optional GitHub release checks (every 2 h), and optional `huggingface.co` model revision checks (every 24 h).
- **Verified updates & downloads.** `install.ps1` and release archives are checked against `SHA256SUMS`; non-HTTPS redirects are blocked.
- **Clipboard & secret hygiene.** Dictated text and copied API tokens are excluded from Windows Clipboard History and cloud sync. The previous clipboard is restored after 1 s.
- **Clean local logs.** Logs rotate in `logs\` (5 × 1 MB) without dictated text, window titles, or `dictlearn` failure words.
- **Opt-in archive only.** `history.jsonl` (last 100 takes) and `history_audio\` (200 MiB cap) are off by default; turning history off deletes both. `Documents\VibeForma\Recordings\` holds your system-audio WAV/TXT/SRT files.

---

## Docs & community

- **Website & docs:** [vibeforma.pro](https://vibeforma.pro) · [Russian site](https://vibeforma.pro/ru/) · [Introduction](https://vibeforma.pro/introduction/) · [Installation](https://vibeforma.pro/installation/) · [Comparison](https://vibeforma.pro/comparison/) · [Updates](https://vibeforma.pro/updates/) · [Troubleshooting](https://vibeforma.pro/troubleshooting/) · [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)
- **Community:** [Releases](https://github.com/FormaMindPro/vibeforma/releases) · [Issues](https://github.com/FormaMindPro/vibeforma/issues) · [Discussions](https://github.com/FormaMindPro/vibeforma/discussions) · [FormaMind Community](https://formamind.pro/community/)
- **The text was not pasted after dictation** — if the active window changed while you spoke, the text waits in the panel draft with Insert, Copy, and Cancel actions.

## Repository layout

<details>
<summary><strong>Files &amp; modules (v0.7.3)</strong></summary>

```text
app/
  main.py                 entry shim re-exporting vibeforma
  vibeforma/              service core: app.py, service.py, http_api.py, api_engines.py,
                          mcp_server.py, pipe.py, updates.py, model_updates.py, selftest.py
  audio.py                16 kHz capture, cached FIR resampler, Silero VAD, live partials
  asr.py                  faster-whisper engine (offline-first, model swap, batching)
  asr_gigaam.py           GigaAM dictation engine (in-memory streaming, word timestamps)
  gigaam_files.py         GigaAM file transcription (VAD intervals, inference_mode batches)
  external_asr.py         OpenAI-compatible external ASR client (VoiceStudio preset)
  opencode_client.py      opt-in OpenCode V2 loopback post-ASR rewriting client
  annotate.py             multi-monitor & one-click window capture, redesigned overlay, CF_DIB paste
  archive.py              local JSONL phrase archive (retention, raw_text, MD/TXT/CSV export)
  commands_ui.py          Voice commands Settings tab and actions editor
  help_links.py           dynamic RU/EN vibeforma.pro inline help links
  meetings.py             dual-stream local meeting store, exports, _trash retention
  meetings_cli.py         standalone Meetings CLI (list/show/chapters/search/export)
  meetings_ui.py          Meetings Settings tab (tkinter)
  meeting_capture.py      live mic + WASAPI loopback dual-stream capture
  meeting_hud.py          portrait floating Meetings HUD (348x560)
  meeting_notes.py        local heuristic chapters/summary + optional OpenCode V2 writer
  meeting_search.py       full-text meeting search (exact phrase, RU/EN stemming, fuzzy)
  engine_catalog.py       engine probes, selection, and rollback reasons
  model_catalog.py        models, sizes, defaults for Whisper and GigaAM
  model_store.py          one model per engine, two on disk total
  model_files.py          GigaAM checkpoint URLs and hashes (stdlib)
  gigaam/                 vendored GigaAM package (MIT, 13 modules)
  file_jobs.py            job queue with dictation priority, pause, cancel
  transcript.py           PyAV decode and TXT/JSON/SRT/VTT formatting
  insert.py               layout-independent Shift+Insert, clipboard restore, focus guard
  hotkey.py               global hotkey listener (layout-independent hold/toggle)
  hud.py                  monitoring panel (tkinter, own thread)
  settings_window.py      12-tab settings dialog (4-block sidebar, inline ? links, Ctrl+K)
  stats_ui.py             Statistics Settings tab (30d/90d/All, Open stats.json, Export CSV)
  window_layout.py        shared geometry and monitor placement helpers
  winfx.py                64-bit Win32 DPI, rounding, and window styling helpers
  tray.py                 system tray icon and menu (pystray)
  doctor.py               built-in diagnostics (--doctor)
  config.py               config.json defaults, device lookup, CUDA bootstrap
  i18n.py                 UI string loader (locales/*.json)
  locales/                en.json, ru.json
  assets/                 icon.png, icon.ico
  requirements*.txt       base, CUDA, and GigaAM (CPU index, hashed) dependencies
  mcp.cmd                 MCP stdio server launcher
  vibeforma.cmd           unified CLI launcher (--start/--stop/meetings)
  run.cmd                 service / CLI launcher
  uninstall.cmd / .py     uninstaller (shortcuts, Apps entry, --remove-data/--keep-data)
install.cmd / .ps1 / .py  one-command bootstrap and installer entry point
install_core.py           installer transaction, validation, and orchestration
install_env.py            environment probes (Windows, Python, GPU, disk)
install_steps.py          venv, deps, models, and shortcut steps
install_system.py         Windows registry, shortcuts, and Apps entry helpers
```

</details>

## Development & license

Tests run offline without a model or GPU:

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python tools\ruff_gate.py
```

The repository is English-only outside localization resources (`app/locales/*.json`, installer Russian strings, ru/uk ASR prompts, and `README.ru.md`); `tests/test_english_only.py` enforces this rule.

**License:** [MIT](LICENSE).

<p align="center"><sub>Built by <a href="https://formamind.pro">FormaMind</a>. Speak on Windows — clean text lands right at your cursor.</sub></p>
