# Meeting Copilot

**Live translation of English meetings into your language, and suggested answers when it is your turn to speak.**
Runs on your own computer, works with the AI you already have (Claude, ChatGPT, Gemini, an API key, or a model
running locally), and floats over your meeting as a see-through glass panel.

```
meeting audio ─▶ speech recognition (on your computer) ─▶ your AI ─▶ translation + suggested answer
                  Parakeet / Whisper, audio never leaves     Claude, ChatGPT, Gemini, OpenAI,
                                                              OpenRouter, Groq, Ollama, ...
```

![Meeting Copilot: live Persian translation of an English meeting, with a suggested answer on the right](docs/screenshot.png)

*A demo meeting: every line is translated as it is spoken, and when someone asks "Sam" a question, a ready answer appears on the right (in English to say, with the translation below).*

## Why this exists

Working in English as a second language, the hard part of a meeting is not the vocabulary. It is keeping up
with five or six people talking fast, catching the moment a question is aimed at you, and answering in clear,
simple English with the right facts, right away.

Subtitles do not help with that: they show what was said, not what to say. Meeting assistants that join the
call as a bot record everyone, send the audio to a third party, and write notes after the meeting, when it is
too late. And most of them only work with one AI vendor.

Meeting Copilot is built for the person in the meeting, during the meeting:

- **You understand everything as it is said**: each sentence appears in your language about a second after the
  speaker pauses, and stays put (no flickering rewrites).
- **You know what to say when it is your turn**: press **My turn** right before you unmute, and it suggests a
  short spoken answer in simple English, built from your own notes and what was just said, with the
  translation underneath so you know exactly what you are about to say.
- **It knows your work**: paste a summary of what you did (or let the included `/meeting-brief` skill send it
  from your coding assistant), and answers use your real numbers, decisions and status.
- **Your audio stays on your machine**: speech recognition runs locally. Only text goes to the AI you chose.
- **No bot in the call** and nothing for the other people to install.

## What it does

| | |
|---|---|
| **Live translation** | Every line from the meeting, in English (small) and your language (large). Any target language: Persian, Arabic, Spanish, Turkish, Chinese, ... |
| **My turn** | Press it (button or **Alt+Shift+A**) before you speak: it suggests what to say now, then answers each new question in the room, including ones to the whole group. Turns itself off after 3 quiet minutes. By default nothing is suggested outside your turn, so a busy meeting stays calm. |
| **💡 My idea** | When others are discussing something and you want to propose an idea, press **💡 Idea** (or **Alt+Shift+I**): it suggests one concrete idea for the current topic that you can say as is or adjust. Type a rough idea first (in any language) and it turns that into what to say. |
| **Always answer** | Optional: suggest an answer whenever someone asks *you* something by name. |
| **Work brief** | Paste a summary of your recent work; answers about that work use its facts. |
| **Prepare** | Notes for this meeting (status, numbers, expected questions, instructions such as "don't promise dates") and an "About me" profile used in every meeting. |
| **Summary** | One click writes the meeting notes: summary, decisions, your action items, others' action items, questions you were asked, open points. |
| **Ask** | Ask anything about a past meeting: "What did they say about the deadline?", "Write a follow-up email". |
| **Glass panel** | A frosted, see-through panel inside Google Meet / Teams / Zoom web (Chrome extension), or a floating always-on-top window over any app. |
| **Sessions** | Every meeting is saved on your computer (`data/sessions/`). Summaries of earlier meetings are used as background. |

## Requirements

- **Python 3.12+** and [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`, or on Windows `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`).
- **macOS, Windows or Linux.** On Apple Silicon Macs (M1 and later) speech recognition runs on the GPU and is
  very fast (~0.1 s per sentence). Elsewhere it uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
  on the CPU (or an NVIDIA GPU if you have one).
- **One AI** from the list below.
- Google Chrome (or any Chromium browser) for the glass panel inside the meeting tab. Optional.

## Quick start

```bash
git clone https://github.com/KianooshSoleimani/meeting-copilot.git
cd meeting-copilot
uv run meeting-copilot
```

The first run installs everything, creates `config.toml`, downloads the speech model (a few hundred MB to
2.5 GB, once), and opens `http://127.0.0.1:8765`.

Then:

1. Open `config.toml` and set your **name**, the **language** to translate into, and your **AI provider**
   (next section). Restart with `Ctrl+C` and `uv run meeting-copilot`.
2. Click **+ New session**, open **Prepare**, and write a few lines about what you will be asked.
3. Join your meeting. Translation starts as people speak. Press **My turn** when your turn comes.

To try it without a meeting: `uv run meeting-copilot --no-audio`, then type a sentence in the box at the
bottom and press **Shift+Enter** (as if someone said it), or **Enter** to ask for an answer.

## Choose your AI

Set `provider` in the `[llm]` section of `config.toml`. **Keys are never written in the config**: put them in
an environment variable (for example in `~/.zshrc`, `~/.bashrc`, or Windows *Environment Variables*).

| You have | `provider` | Setup | Default models (change with `model = "..."`) |
|---|---|---|---|
| Claude subscription (Pro / Max) | `claude-code` | Install [Claude Code](https://docs.claude.com/en/docs/claude-code), run `claude auth login` once | `haiku` translates, `sonnet` answers |
| Anthropic API key | `anthropic` | `export ANTHROPIC_API_KEY=...` | `claude-haiku-5-5`, `claude-sonnet-5-5` |
| ChatGPT subscription (Plus / Pro) | `chatgpt` | Install the [Codex CLI](https://github.com/openai/codex), run `codex login` once | your plan's default |
| OpenAI API key | `openai` | `export OPENAI_API_KEY=...` | `gpt-5-mini` |
| Google AI Studio key (free tier available) | `gemini` | Key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey), `export GEMINI_API_KEY=...` | `gemini-3.5-flash-lite`, `gemini-3.5-flash` |
| Google account with Antigravity | `antigravity` | Install Antigravity, open it and sign in | `gemini-3.6-flash` |
| OpenRouter (hundreds of models, one key) | `openrouter` | `export OPENROUTER_API_KEY=...` and set `model`, e.g. `"meta-llama/llama-3.3-70b-instruct"` | set `model` |
| Groq (very fast) | `groq` | `export GROQ_API_KEY=...` and set `model` | set `model` |
| DeepSeek | `deepseek` | `export DEEPSEEK_API_KEY=...` | `deepseek-chat` |
| Mistral | `mistral` | `export MISTRAL_API_KEY=...` | `mistral-small-latest` |
| **Fully local, no account** | `ollama` | Install [Ollama](https://ollama.com), `ollama pull qwen2.5:7b`, set `model = "qwen2.5:7b"` | set `model` |
| Local with LM Studio | `lmstudio` | Load a model in [LM Studio](https://lmstudio.ai) and start its server | set `model` |
| Any other OpenAI-style API | `openai-compatible` | Set `base_url`, `model`, and `api_key_env` (the name of the variable holding the key) | set `model` |

Examples:

```toml
[llm]
provider = "claude-code"          # your Claude subscription, nothing else to set
```

```toml
[llm]
provider = "openai"
model = "gpt-5-mini"              # key in the OPENAI_API_KEY environment variable
```

```toml
[llm]
provider = "ollama"
model = "qwen2.5:7b"              # everything stays on your computer
```

```toml
[llm]
provider = "openai-compatible"
base_url = "https://api.together.xyz/v1"
api_key_env = "TOGETHER_API_KEY"
model = "meta-llama/Llama-3.3-70B-Instruct-Turbo"
```

**Speed tips.** Translation needs a fast model; answers and notes benefit from a smarter one, so you can set
`translate_model` and `answer_model` separately. Keep `*_thinking = "minimal"` for live use. A fast cloud model
typically shows the translation about a second after the speaker pauses and starts an answer within about two
seconds. A local model depends on your hardware: a 7-8B model on a recent laptop is usable for translation;
answers are better with a bigger model.

If the AI cannot be reached, the app shows a red banner with the exact fix (log in, set the key, start Ollama).
Speech recognition keeps working without an AI.

## Hear the other people

- **Simplest:** the default microphone hears everyone. Nothing to set, but every line counts as
  "them", so your own questions can look like questions to you.
- **Tell you and the others apart (recommended):** give the app the meeting sound and your mic separately.
  - **macOS:** install [BlackHole](https://github.com/ExistentialAudio/BlackHole) (`brew install --cask blackhole-2ch`,
    then `sudo killall coreaudiod` or a restart), run `swift tools/make-meeting-output.swift` to create
    *Meeting Copilot Output* (your speakers + BlackHole; use headphones instead with
    `swift tools/make-meeting-output.swift "<headphones name>"`), choose it as the speaker in your meeting app
    (set the volume there: the volume keys don't control a multi-output device), then run
    `uv run meeting-copilot --them-device BlackHole --me-device "MacBook Pro Microphone"`.
    With laptop speakers the mic also hears the meeting; the echo filter (`echo_filter`, on by default)
    drops mic lines that only repeat what the meeting audio just said, so only your own speech is labelled as you.
  - **Windows:** install [VB-CABLE](https://vb-audio.com/Cable/), set the meeting app's speaker to *CABLE Input*,
    turn on *Listen to this device* for CABLE Output in Sound settings so you still hear it, then run
    `uv run meeting-copilot --them-device "CABLE Output"`.
  - **Linux (PulseAudio / PipeWire):** record the *Monitor of* your output device: pick its name from
    `--list-devices` (or select it for this app in `pavucontrol` → *Recording*).
- `uv run meeting-copilot --list-devices` shows the names to use. Put them in `config.toml` (`[audio]`) to keep them.

Your own lines (`me_device`) are transcribed for context only, never translated.

## The glass panel

**Inside the meeting tab (Chrome extension).** Works with Google Meet, Teams on the web, Zoom on the web, any page.

1. Open `chrome://extensions` and switch on **Developer mode** (top right).
2. Click **Load unpacked** and choose the `chrome-extension` folder of this project.
3. Start the app: `uv run meeting-copilot --no-browser`.
4. On the meeting tab, click the extension icon or press **Alt+Shift+M**. Press again to hide.

Drag the bar at the top to move it, the corner to resize, the slider for how see-through it is.
In the panel: **▶ My turn** (also **Alt+Shift+A**), **💡 Idea** (your own suggestion; also **Alt+Shift+I** on the full page), **Always** (answer whenever you are asked), **📋** (work brief),
and **🎙** (Google Meet only: follow your microphone, so unmuting turns My turn on and muting turns it off).

**Over any app (Zoom, Teams, Slack desktop):** `uv run meeting-copilot --glass` opens a frameless see-through
window that stays on top. Drag it by its top strip.

## Work brief from your coding assistant

If you spent the day working with an AI coding assistant, the skill in `skills/meeting-brief/` turns that session
into a short brief (what you did, results, decisions, problems, next steps, likely questions with answers) and
sends it to the copilot, so you can answer questions about that work in the stand-up.

- **Claude Code:** copy the folder to `~/.claude/skills/meeting-brief/` and type `/meeting-brief` at the end of a session.
- **Other assistants (Codex, Cursor, Gemini, ...):** paste the text of `skills/meeting-brief/SKILL.md` as a prompt
  at the end of the session, or paste the brief it writes into **Prepare → Work brief**.

The brief never includes passwords, keys or private addresses, and the copilot's API only listens on your own
computer (`127.0.0.1`).

## Settings

Everything is in `config.toml` (created from `config.example.toml`, with comments):

- `[me]` your name, nicknames, and the target `language`.
- `[llm]` provider, models, `always_answer`, `live_preview` (draft the translation while people still talk; more AI calls).
- `[answers] turn_minutes` how long **My turn** stays on without a new question.
- `[stt] model` speech recognition (`auto`, or e.g. `base.en` for slower computers, `distil-large-v3` for better
  accuracy) and a `glossary` of names and terms.
- `[audio]` input devices and pause detection.

Command line: `--no-audio`, `--no-browser`, `--glass`, `--port 8765`, `--data <folder>`, `--them-device`, `--me-device`, `--list-devices`.

## Privacy

- Audio is processed on your computer and never stored or sent anywhere.
- The transcript text, your notes and your profile are sent to the AI provider you choose, and only to it.
  With `ollama` or `lmstudio`, nothing leaves your computer at all.
- Sessions are saved as JSON files in `data/sessions/` on your computer. Delete them whenever you like.
- `config.toml`, `profile.md` and `data/` are in `.gitignore`, so your settings and meetings are never committed.
- Check your company's rules before using any tool that transcribes a meeting.

## How it works

```
src/meeting_copilot/
  audio.py    microphone capture and sentence cutting (energy-based voice detection)
  stt.py      speech recognition: Parakeet / Whisper on Apple Silicon, faster-whisper elsewhere
  llm.py      AI providers and the prompts for translation, answers, notes and questions
  app.py      the pipeline, "My turn", the local web server and its API
  store.py    sessions on disk
  static/     the web page (full view, and the compact overlay with ?overlay=1)
  glass.py    the floating see-through window
chrome-extension/      the glass panel for Chrome
skills/meeting-brief/  the work-brief skill
```

A sentence is translated once, after the speaker pauses, so text on screen never jumps. Translation and
question detection come from one short AI call per sentence; answers stream word by word.

Local API (for scripts): `POST /api/turn {"toggle": true}`, `POST /api/brief {"text": "...", "mode": "append"}`,
`GET /api/state`, `GET /api/sessions`.

## Troubleshooting

- **Red banner "... cannot be reached"**: follow the text in the banner (log in, set the key, start Ollama), then restart.
- **Nothing is transcribed**: check `--list-devices`, and that your terminal app has microphone permission
  (macOS: *System Settings → Privacy & Security → Microphone*).
- **Translation is slow**: use a faster model for `translate_model`, keep `translate_thinking = "minimal"`, or try
  `groq` / a smaller local model.
- **Recognition makes mistakes with names**: add them to `[stt] glossary`, and your nicknames to `[me] aliases`.
- **The extension shows "Meeting Copilot is not running"**: start the app; the panel connects by itself. It expects port 8765.

## License

[MIT](LICENSE) © Kianoosh Soleimani
