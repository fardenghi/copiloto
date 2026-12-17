# copiloto

![macOS](https://img.shields.io/badge/macOS-000000?style=flat-square&logo=apple&logoColor=white)
![Linux](https://img.shields.io/badge/Linux-FCC624?style=flat-square&logo=linux&logoColor=black)
![Windows](https://img.shields.io/badge/Windows-0078D4?style=flat-square&logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python_3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![Claude](https://img.shields.io/badge/Claude-D97757?style=flat-square&logo=anthropic&logoColor=white)
![Whisper](https://img.shields.io/badge/Whisper-412991?style=flat-square&logo=openai&logoColor=white)
![MLX](https://img.shields.io/badge/MLX-555555?style=flat-square&logo=apple&logoColor=white)
![faster-whisper](https://img.shields.io/badge/faster--whisper-76B900?style=flat-square&logo=nvidia&logoColor=white)
![Silero VAD](https://img.shields.io/badge/Silero_VAD-00A67E?style=flat-square)
![uv](https://img.shields.io/badge/uv-DE5FE9?style=flat-square&logo=uv&logoColor=white)
![MIT License](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)

A live assistant for video calls. It transcribes the call as it happens (Meet, Zoom,
Teams, or any other app), and when you press a key it asks Claude to answer **the last
question you were asked**. The answer comes back in **your** voice, ready to say out
loud, and it is grounded in **your** documents.

Runs on macOS, Linux and Windows.

```
18:20:06 One alternative would be to validate the token centrally, right?
18:20:19 So why do you validate it in every service?

━━━ Claude (claude-haiku-5-5) ━━━
Because that way no service depends on the gateway being configured correctly. If
someone reaches a service directly, it still gets rejected. The cost is repeating the
check, but it's a shared library and it adds almost no latency.
(first token 0.9s · total 2.1s)
```

## How it works

```
computer audio ──► Silero VAD ──► Whisper (local) ──► transcript
                   is it speech?                          │
                                                          ▼
              key ──► last 60 s + your documents ──► Claude ──► answer
```

- **Captures** whatever your computer is playing, not your microphone, and needs no
  virtual audio drivers:

  | System | How |
  |---|---|
  | macOS 14.2+ | [audiotee] (Core Audio taps) |
  | Linux | The PulseAudio / PipeWire *monitor* of your output device, via [SoundCard] |
  | Windows | WASAPI loopback of your output device, via [SoundCard] |

- **Filters out noise** with [Silero VAD], so only audio with speech reaches Whisper.
  Without this step Whisper invents "Thank you." or "Music" over silence and keeps the
  CPU or GPU busy for nothing.
- **Transcribes locally**. Audio never leaves your computer:

  | Hardware | Engine |
  |---|---|
  | Apple Silicon | Whisper on [MLX] (Apple GPU) |
  | NVIDIA GPU (Linux, Windows) | [faster-whisper] on CUDA |
  | Anything else | [faster-whisper] on CPU, with small models by default |

- **Answers** with Claude when you ask. Only text is sent: the last few seconds of the
  transcript plus your context documents (cached, so they don't slow down each answer).
- **Stays light**: while nobody is speaking it uses under 1% CPU, and it runs at low
  priority so it won't stutter whatever you're presenting.

## Requirements

- **macOS** 14.2 or later (Apple Silicon recommended), **Linux** with PulseAudio or
  PipeWire (Ubuntu 22.04+ works out of the box), or **Windows** 10/11.
- [uv]. On macOS, also the Xcode command line tools (`xcode-select --install`) to build
  audiotee.
- One of:
  - an **Anthropic API key** (`ANTHROPIC_API_KEY`): fastest, first word in ~1 s; or
  - a **Claude plan** with [Claude Code] installed and signed in: uses `claude -p`,
    first word in ~2 s.

## Installation

**macOS and Linux**

```bash
git clone https://github.com/fardenghi/copiloto.git
cd copiloto
./setup.sh
```

**Windows** (PowerShell)

```powershell
git clone https://github.com/fardenghi/copiloto.git
cd copiloto
powershell -ExecutionPolicy Bypass -File setup.ps1
```

The setup script downloads Silero VAD (checking its checksum), installs the Python
dependencies, builds audiotee on macOS, and creates your `config.toml`. The first run
downloads the Whisper model for your language (0.5 to 3 GB; see [Languages](#languages)).

## Giving it context

This is the step that matters most: Claude answers **only** from what you give it.
Everything lives in `config.toml`, which is personal and git-ignored. A complete,
commented example is in [`config.example.toml`](config.example.toml).

### 1. Your documents: `[context].files`

List the files Claude should know. Paths accept `~` and globs (`**` matches every
subfolder):

```toml
[context]
files = [
  "~/projects/my-project/README.md",
  "~/projects/my-project/docs/**/*.md",
  "~/Documents/interview-notes.md",
]
```

- **What works:** any text file, such as Markdown, source code, your slides' text,
  notes, a script, or a résumé in `.md`. PDF and `.docx` files are not read directly:
  export them to text or Markdown first.
- **How much:** as much as you need. Up to about 150k tokens (~600 KB of text) fits
  comfortably. At startup it prints how many files it loaded and roughly how many
  tokens they add up to, and it warns you in yellow if a pattern matched nothing.
- **What pays off most:** a short file with *your own* answers to the questions you
  expect. Claude uses it almost verbatim, so it sounds like you.

### 2. Documents that keep changing: `[context].refresh`

If your slides or docs live in a git repo that's still being edited, list it here. At
startup it runs `git pull` and shows when the last commit was. You still need to list
the files themselves in `files`.

```toml
refresh = ["~/projects/my-slides"]
```

Context is read **once, at startup**. If you change something, restart (Ctrl+C, then
start it again).

### 3. How to use the context: `[context].notes`

Free-form instructions for Claude about your documents, such as what to prioritize or
what each file is:

```toml
notes = "slides.md is what I'm presenting: if it conflicts with the docs, prefer slides.md."
```

### 4. Who you are and how you talk: `[you]`

Claude writes what **you** are going to say, so describe yourself:

| Key | What it's for |
|---|---|
| `name` | Your name: Claude is writing for you. |
| `counterpart` | Who you're answering ("the interviewer", "the professor", "the client"). |
| `situation` | What's going on, in two or three lines. |
| `tone` | How you talk: register, first person singular or plural, filler words. |
| `example` | A paragraph written the way you'd say it. **This is what nails your voice.** |

These can be written in any language.

## Languages

Set `[audio].language` to the call's language code (`en`, `es`, `pt`, `fr`, `de`, `it`,
`ja`, … any of the ~100 languages Whisper supports), or to `"auto"` to detect it. Claude
answers in that same language, even if your documents are in another one.

With `whisper = "auto"` (the default), the transcription model is picked by language
and hardware:

| Language | Model on GPU (Apple, NVIDIA) | Why |
|---|---|---|
| English (`en`) | `distil-whisper-large-v3` | English-only: faster than turbo, with similar accuracy. |
| Thai (`th`), Cantonese (`yue`) | `whisper-large-v3` | Turbo loses noticeable accuracy on these. |
| Everything else, and `"auto"` | `whisper-large-v3-turbo` | The best speed/accuracy balance across languages. |

When transcribing on **CPU**, `light = "auto"` switches to `whisper-small` (`small.en`
for English): the large models fall behind real time there. On an M2 CPU, a 7.6 s
sentence took 1.5 s with `small` and 6.1 s with `large-v3-turbo`. Set `light = false`
to force the large models, or `light = true` to use the small ones on a GPU too.

To use a specific model, put its name in `whisper` (a Hugging Face repo for MLX, a
[faster-whisper model name][fw-models] otherwise), or set `COPILOTO_WHISPER`.

With a fixed language, everything is transcribed *as if* it were that language. If the
call mixes languages, use `"auto"`.

## Usage

```bash
./copiloto                                   # macOS / Linux, with your Claude plan
ANTHROPIC_API_KEY=sk-ant-... ./copiloto      # with an API key (faster)
```

```powershell
.\copiloto.cmd                               # Windows
```

| Action | What it does |
|---|---|
| **Enter** (empty) | Answers the last question that was heard. |
| **Ctrl+Alt+Space** | Same, from any window (see the notes below). |
| **type something + Enter** | Your own follow-up ("say it in one sentence", "what about X?"). It remembers its last answers. |
| **Ctrl+C** | Quits. The transcript is saved to `transcripts/YYYY-MM-DD.txt`. |

Notes per system:

- **macOS** asks for permission to record system audio the first time, and for
  *Input Monitoring* for your terminal if you use the global hotkey.
- **Linux**: the global hotkey works on X11. On Wayland (the Ubuntu default) it isn't
  available, so use Enter in the terminal.
- **Windows**: audio is captured from the *default* output device. If the call plays
  through headphones, make them the default device.

**Before an important call**, do a two-minute test: play a video of someone talking,
press Enter, and check the answer makes sense.

### Settings

| Key or variable | What it changes |
|---|---|
| `[model].api` / `COPILOTO_MODEL` | Model used with an API key (default `claude-haiku-5-5`; `claude-sonnet-5-5` reasons better and takes ~1 s longer). |
| `[model].plan` | Model used with your plan (`haiku`, `sonnet`). |
| `[audio].language` / `COPILOTO_LANGUAGE` | The call's language (`en`, `es`, …, or `auto`). See [Languages](#languages). |
| `[audio].whisper` / `COPILOTO_WHISPER` | Transcription model (`auto` picks one by language and hardware). |
| `[audio].light` | Small models: `"auto"` (only on CPU), `true`, or `false`. |
| `[audio].engine` / `COPILOTO_ENGINE` | `auto`, `mlx` (Apple Silicon) or `faster-whisper`. |
| `[audio].context_seconds`, `focus_seconds` | How much transcript is sent, and the final stretch where the question is expected. |
| `COPILOTO_VAD` | Speech detector sensitivity (default 0.5; lower it if quiet voices are missed). |
| `COPILOTO_CONFIG` | Path to a different config file. |

## Privacy

- Audio **never leaves your computer**: transcription is local.
- Only text is sent to Claude: the last seconds of the transcript and your documents.
- Transcripts are saved to `transcripts/`, which is git-ignored.
- You'll be transcribing other people. Let them know, and follow the rules of wherever
  you use it (exams or interviews, for example, may not allow it).

## License

copiloto is released under the **MIT** license: see [`LICENSE`](LICENSE).

It doesn't bundle any third-party code or models. The setup scripts and `uv` download
them, each under its own license:

| Component | Used for | License |
|---|---|---|
| [audiotee] | System audio capture (macOS) | MIT |
| [SoundCard] | System audio capture (Linux, Windows) | BSD-3-Clause |
| [Silero VAD] | Speech detection | MIT |
| [MLX Whisper][MLX] | Transcription on Apple Silicon | MIT |
| [faster-whisper] / [CTranslate2] | Transcription on Linux, Windows and Intel Macs | MIT |
| [Whisper][whisper-models] and [Distil-Whisper][distil] models | Transcription | MIT |
| [ONNX Runtime] | Runs Silero VAD | MIT |
| [pynput] | Global hotkey | LGPL-3.0 |
| [Anthropic Python SDK] | Claude client | MIT |

Use of Claude is subject to Anthropic's terms.

[audiotee]: https://github.com/makeusabrew/audiotee
[SoundCard]: https://github.com/bastibe/SoundCard
[Silero VAD]: https://github.com/snakers4/silero-vad
[MLX]: https://github.com/ml-explore/mlx-examples/tree/main/whisper
[faster-whisper]: https://github.com/SYSTRAN/faster-whisper
[fw-models]: https://github.com/SYSTRAN/faster-whisper#model-conversion
[CTranslate2]: https://github.com/OpenNMT/CTranslate2
[whisper-models]: https://huggingface.co/openai/whisper-large-v3-turbo
[distil]: https://huggingface.co/distil-whisper/distil-large-v3
[ONNX Runtime]: https://github.com/microsoft/onnxruntime
[pynput]: https://github.com/moses-palmer/pynput
[Anthropic Python SDK]: https://github.com/anthropics/anthropic-sdk-python
[uv]: https://docs.astral.sh/uv/
[Claude Code]: https://claude.com/claude-code
