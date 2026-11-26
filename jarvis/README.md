# Jarvis

An **audio-only** personal assistant: an ESP32 for ears, mouth and a button; a Claude Code brain on your own
subscription; background workers for the heavy lifting.

```
                           ┌────────────────────── jarvisd (always-on machine) ──────────────────────┐
 ESP32 ── Wi-Fi ─ PCM ───► │ STT ─► FRONT DESK  (headless Claude Code, haiku, one session per thread) │
 mic · speaker · button ◄─ │        │   say() ─► speaks immediately (streamed)      ─► TTS ─► ESP32 │
                           │        ├─ memory · to-dos · notes · schedules · Sonos · Hue · sessions    │
                           │        └─ task_start ─► WORKERS (sonnet, own sessions) ─► announce when done
                           └───────────┬───────────────────────────┬──────────────────────┬──────────┘
                                 server worker              laptop companion        cloud worker (optional)
                              (same machine)        (you run it when the laptop is on)  claude -p --cloud <id>
```

**How it answers.** You hold the button and talk. The front desk is a small, quick Claude Code session. For anything slow it
calls the `say` tool first ("Okay, I'll look into that."): the server streams that sentence to the speaker *immediately*,
while the session carries on (usually handing the job to a worker via `task_start`). The final answer streams after it. If a
job outlives the request, the answer is queued and the ESP32 announces it when it arrives. Every turn is billed to your Claude
subscription: the daemon spawns the real `claude` CLI, as T3 Code does.

## Features

| | |
|---|---|
| **Talk** | Push-to-talk. Tones for ready / listening / thinking / error (no screen). Double-tap approves a new feature. |
| **Memory** | Core memory file (always in context) + SQLite full-text long-term memory (relevant memories auto-injected each turn) + searchable conversation log + a persistent Claude session per thread. |
| **To-dos** | `todo_add/list/done/update/delete`; a due time also schedules a spoken reminder. |
| **Schedules** | `daily 07:30`, `weekdays 08:00`, `weekly mon 18:00`, `every 2 hours`, `once …`, or cron. Modes: *say* (speak text), *ask* (run it as a request and speak the answer, e.g. a morning briefing), *task* (start a background job). Stale runs after downtime are skipped, not replayed. |
| **Research** | `task_start(kind=research)` → a worker does web research and writes `workspace/research/<topic>.md` with sources and caveats; Jarvis announces it, can read it back (`research_read`) and edit it (its file tools, or another task). |
| **Build things** | `task_start(kind=build)`: files under `workspace/projects/`, optionally published as an Artifact. |
| **Notes for each other** | A shared mailbox (`notes_post/notes_read`) between Jarvis, its workers, the laptop and **your other Claude sessions**: add `http://<server>:8787/mcp` as an MCP server (header `Authorization: Bearer <token>`) and any session can leave/read notes, to-dos and memories. That endpoint exposes a deliberately small tool subset. |
| **Sessions** | Cloud/other agents via Claude Code's built-in `ListAgents`/`SendMessage`; sessions on the server machine via `local_sessions_*` (untrusted-content wrapped). |
| **Artifacts** | Claude Code's built-in `Artifact` tool; links go to your notes inbox (it's audio-only). |
| **Smart home** | Sonos (local UPnP: play/pause/skip/volume/mute/what's playing) and Philips Hue (local API: on/off, brightness, warmth, colours, rooms, scenes). |
| **Self-extension** | Playbooks (no-code instructions) and plugins (Python tools it drafts, validates in a separate process, and asks you to approve; versioned, rollback). |
| **Laptop companion** | `companion/jarvis_companion.py`: runs on your laptop (Windows/macOS/Linux), connects *outward*, claims tasks and runs them as headless Claude Code on **your laptop's login**, in a work folder (plus any `--allow-dir` you list). When it's off, tasks go to the server (or the cloud worker). |

## Status: what's verified, what isn't

Verified live on the machine this was built on, against the real `claude` CLI (2.1.x): front desk + MCP tools + session
resume; `say` streaming; research delegation end to end (a 90-second Haiku worker produced a sourced 1,800-word document,
then the announcement event and inbox note); to-dos and schedules created by voice-style requests; graceful failure when
Hue isn't set up; self-extension with approval; `ListAgents`; local-session messaging; artifact publishing; 48 automated tests
(fake `claude`, fake Sonos/Hue servers, the real companion script against a test server).

**Not verified:**
- **Firmware** has never been compiled or flashed (toolchain downloads were blocked in the sandbox); it was only syntax/type-checked against stub headers. Expect small fixes on first build.
- **Real Sonos / Hue**: tested against fakes written from the protocols' documentation, not your devices. SSDP discovery and Hue pairing are untested.
- **Cloud worker**: `claude -p "…" --cloud <session-id>` exists, but in the sandbox it answered "Session expired, run /login", so the path is untested. It likely needs a full `claude auth login`, not just `setup-token`.
- **Laptop**: the companion was tested on Linux only. Your PC is Windows; I couldn't reach it from here (its folders aren't offered to cloud sessions).
- ElevenLabs STT/TTS against the live API, real local STT/TTS engines, https from the ESP32, spoken-round-trip latency, anything on real audio hardware.

## Server setup

Python 3.10+, the [Claude Code CLI](https://code.claude.com), and an **always-on machine** (Pi, home server, VPS), because
the ESP32 needs something that stays reachable. For Sonos/Hue it must be on your home network (or reach it, e.g. via Tailscale).

```bash
cd jarvis && cp .env.example .env     # model, timezone, voice
claude setup-token                    # once; put the token in .env as CLAUDE_CODE_OAUTH_TOKEN
python3 -m jarvisd doctor
python3 -m jarvisd token              # the device token
python3 -m jarvisd serve              # open http://localhost:8787/ for a text console
python3 -m jarvisd home discover      # Sonos speakers + Hue bridge;  home pair-hue  (press the bridge button first)
```
`deploy/jarvisd.service` is a systemd unit. Over the internet use HTTPS (Caddy, Cloudflare Tunnel) or Tailscale.

**Laptop (Windows):** install Python and Claude Code, `claude auth login`, then in PowerShell:
`$env:JARVIS_URL="http://<server>:8787"; $env:JARVIS_TOKEN="<token>"; python companion\jarvis_companion.py --allow-dir C:\Users\you\projects`

**Cloud fallback (optional, unverified):** start a Claude cloud session once (claude.ai/code), set `JARVIS_CLOUD_SESSION=<its id>`;
`task_start(where=cloud)` then sends the brief to it. If the brain runs on a VPS, the "server" worker is already your always-on fallback.

**Voice:** set `JARVIS_STT`/`JARVIS_TTS` (`elevenlabs`, or `cmd` for local whisper.cpp/piper; needs ffmpeg). Wire format: PCM s16le 16 kHz mono; `/v1/voice` streams the reply and ends when the connection closes.

## ESP32
ESP32-S3 + INMP441 mic + MAX98357A amp + button (pins in `firmware/esp32/include/config.example.h`).
```bash
cd firmware/esp32 && cp include/config.example.h include/config.h && pio run -t upload && pio device monitor
```
Hold to talk · double-tap to approve a new feature · or type in the serial monitor.

## Using your subscription: what the rules say
This drives **your own, unmodified `claude` binary, logged in as you, on your own machines**, the same shape as T3 Code (which launches the
CLIs you already have installed). It never touches or stores OAuth tokens beyond the `CLAUDE_CODE_OAUTH_TOKEN` you generate with
Anthropic's own `claude setup-token`, which Anthropic documents for scripts. Anthropic's docs bar third-party products from offering
Claude.ai login or routing others' requests through Pro/Max credentials and say subscription limits assume "ordinary, individual usage".
They don't explicitly address a personal always-on script, and press coverage describes 2026 changes to billing/limits for
programmatic (`claude -p`/Agent SDK) use that I couldn't confirm. **Treat this as single-user only, and check your plan's current terms and usage meter.**
Don't share the server with anyone else.

## Safety
* Agent runs `--restricted`: file tools confined to `data/workspace`, no shell unless `JARVIS_ALLOW_BASH=1`, no permission prompts.
* Plugins are arbitrary Python once activated: default `JARVIS_SELF_MOD=approve`; read drafts in `data/workspace/plugins_pending/` before approving.
* Other sessions', notes', web and worker text is untrusted data. Notes from the `/mcp` endpoint can be written by anything holding your token: keep the token private.
* Companion tasks only run inside its work folder or `--allow-dir` paths. Outward actions (messaging sessions, publishing) happen only on request and are logged to `data/audit.log`.

## Layout & API
```
jarvisd/  server.py runner.py prompt.py memory.py work.py worker.py schedule.py home.py sessions.py selfmod.py
          toolkit.py builtin.py tools_work.py tools_home.py mcp_server.py speech.py web.py procutil.py __main__.py
companion/jarvis_companion.py    firmware/esp32/    tests/ (python -m unittest discover -s tests)    scripts/live_check.py
```
`POST /v1/ask` · `POST /v1/voice` (PCM in → streamed PCM out) · `GET /v1/events?client=&wait=` · `GET /v1/events/<id>/audio` ·
`POST /v1/approvals/accept|decline` · `GET /v1/tasks` · `GET /v1/plugins` · `GET /v1/memory` · `POST /mcp` · `GET /v1/companion/poll` · `GET /healthz`
