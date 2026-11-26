# Jarvis

A personal assistant with an ESP32 body and a Claude Code brain, running on your **Claude subscription** (no API key).

```
 ┌────────────┐  Wi-Fi, HTTP(S) + bearer token   ┌──────────────────────────── jarvisd ─────────────────────────────┐
 │   ESP32    │ ───── raw PCM audio / JSON ────► │  STT ─► Claude Code (claude -p, resumable session per thread) ─► TTS │
 │ mic·spk·btn│ ◄──── spoken reply + events ──── │            │  MCP tools: memory · sessions · reminders · self-extension │
 └────────────┘                                  │            └─ built-ins: Artifact · ListAgents · SendMessage · Web   │
                                                 └──────────────────────────────────────────────────────────────────────┘
```

The ESP32 cannot run Claude, so it is the ears, mouth and button. The brain, `jarvisd`, is a dependency-free
Python daemon (stdlib only) that drives headless Claude Code, so every request is billed to your subscription.

## What it can do

| Capability | How it works |
|---|---|
| **Talk** | Hold the button, speak, release. Audio → STT → Claude → TTS → speaker. Long jobs return "working on it" and the answer is announced later. |
| **Memory** | *Core memory* (a small file always in context), *long-term memory* (SQLite full-text search; relevant memories are auto-injected each turn), *conversation log* (searchable), plus a persistent Claude session per thread that rotates after N turns (with a save-before-archive step). |
| **Read & message sessions** | Cloud/claude.ai sessions and other running agents: Claude Code's built-in `ListAgents` / `SendMessage`. Claude Code sessions on the server machine: `local_sessions_list/read/send` (reads the `~/.claude` transcripts; sending resumes the session detached and announces the reply). Everything read from other sessions is wrapped as untrusted data. |
| **Publish artifacts** | Claude Code's built-in `Artifact` tool (private by default). Jarvis writes HTML into its sandbox and publishes it. |
| **Add features to itself** | *Plugins* (new Python tools it drafts, validates in a separate process and requests to activate; versioned, with rollback) and *playbooks* (no-code instructions to its future self). See "Self-extension". |
| **Reminders / announcements** | `remind` and `notify` queue events the ESP32 polls and speaks. |

## Honest status

Verified against the real `claude` CLI (2.1.x, subscription login) on the machine this was built on: the headless
runner, MCP server, memory, session resume, self-extension with approval, `ListAgents`, local-session read/send,
artifact publishing, and the HTTP API. 33 automated tests pass (`python -m unittest discover -s tests`), using a fake
`claude` for determinism; `python scripts/live_check.py` runs the live path.

**Not verified:** the firmware has *not* been compiled or flashed (the toolchain could not be downloaded in the build
sandbox). It was syntax/type-checked against stub headers only, so expect to fix small things on first build. Also
untested: ElevenLabs STT/TTS against the live API, the `cmd` voice path with real engines (tested with fakes),
https from the ESP32, and everything on real audio hardware. Latency of a spoken round trip is unmeasured; each
turn spawns a `claude` process, so expect a few seconds before the first word.

## Server setup

Needs Python 3.10+, the [Claude Code CLI](https://code.claude.com), and an **always-on machine** (Raspberry Pi, home
server, VPS). It cannot live in an ephemeral cloud container: the ESP32 needs something that stays reachable.

```bash
cd jarvis
cp .env.example .env              # edit: model, timezone, voice
claude setup-token                # once; put the printed token in .env as CLAUDE_CODE_OAUTH_TOKEN
python3 -m jarvisd doctor         # checks claude, login, ffmpeg
python3 -m jarvisd token          # the device token for the ESP32
python3 -m jarvisd serve          # http://0.0.0.0:8787  (open / for a web console)
python3 -m jarvisd chat           # or talk in the terminal; also: ask "..." | memory | plugins
```
`deploy/jarvisd.service` is a systemd unit. Over the internet, put it behind HTTPS (Caddy, Cloudflare Tunnel) or use
Tailscale; the token is a bearer credential, so don't send it over plain http across the open internet.

Subscription use: this drives *your own* Claude Code login for *your own* assistant. Don't expose it to other
people, and check Anthropic's current terms for automated use of subscription plans.

### Voice
Set `JARVIS_STT` / `JARVIS_TTS` (see `.env.example`): `elevenlabs` (cloud) or `cmd` (any local program, e.g.
whisper.cpp + piper; needs ffmpeg). Audio on the wire is raw PCM s16le, 16 kHz, mono.

## ESP32

Tested design target: **ESP32-S3 + INMP441 mic + MAX98357A amp + a button** (a classic ESP32 works with a shorter
recording buffer; no audio hardware is fine for serial-only bring-up with `AUDIO_ENABLED 0`).

| Part | Pins (defaults, edit in `config.h`) |
|---|---|
| INMP441 | SCK→4, WS→5, SD→6, L/R→GND, VDD→3V3 |
| MAX98357A | BCLK→15, LRC→16, DIN→7, VIN→5V |
| Button | GPIO0 (the BOOT button) to GND |

```bash
cd firmware/esp32
cp include/config.example.h include/config.h     # Wi-Fi, JARVIS_URL, JARVIS_TOKEN
pio run -t upload && pio device monitor
```
Hold the button to talk. **Double-tap** to approve a pending new feature. Or type in the serial monitor.

## Self-extension

* **Playbooks** need no approval: Markdown instructions Jarvis writes for itself (`playbook_save`); names are listed in every prompt.
* **Plugins** are Python. Jarvis drafts `workspace/plugins_pending/<name>.py`, `plugin_validate` imports it in a throwaway process and
  runs its `SELFTEST`, then `plugin_request_activation`. The *active* plugin directory is **outside** the agent's file
  sandbox, so a draft only goes live through `activate()`.
  * `JARVIS_SELF_MOD=approve` (default): you approve (double-tap, web console button, or `python -m jarvisd plugins approve`).
  * `auto`: Jarvis may activate its own. `off`: disabled.
  * New tools appear on the next turn (a fresh MCP process per turn); `plugin_call` runs one immediately.
  * Every version is kept in `data/plugins/.history`; `plugins rollback|disable NAME` undo changes.

**Be clear-eyed:** an activated plugin is arbitrary Python running as the server's user. Validation catches crashes and
hangs, not malice, and it is not a sandbox. That is why the default asks you. Read what it's approving
(`data/workspace/plugins_pending/`) before you tap, and run the server as an unprivileged user.

## Safety model

* The agent runs with `--restricted`: file tools confined to `data/workspace`, no shell (unless `JARVIS_ALLOW_BASH=1`), and `--permission-prompts none` so anything not pre-approved is denied rather than hanging.
* Other sessions' transcripts and web content are untrusted; the prompt and wrappers say so. Prompt injection is mitigated, not eliminated; keep `JARVIS_SELF_MOD=approve`.
* `local_session_send` / `SendMessage` act outward; the prompt requires an explicit request, and local sends are written to `data/audit.log`.
* Secrets: `.env`, `data/token` and `data/` are git-ignored; the DB holds your conversations.

## Layout
```
jarvisd/   server.py (HTTP) · runner.py (claude -p) · prompt.py · memory.py · sessions.py · selfmod.py
           toolkit.py + builtin.py + mcp_server.py (tools) · speech.py · web.py · __main__.py (CLI)
firmware/esp32/   PlatformIO project        tests/   unittest suite + fake claude        scripts/live_check.py
```
## HTTP API (bearer token)
`POST /v1/ask {text, channel?, thread?}` · `POST /v1/voice` (PCM in → PCM out, `X-Jarvis-*` headers) ·
`GET /v1/events?client=` · `GET /v1/events/<id>/audio` · `POST /v1/approvals/accept|decline` · `GET /v1/plugins` · `GET /v1/memory?q=` · `GET /healthz`
