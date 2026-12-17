# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "anthropic",
#   "numpy",
#   "onnxruntime",
#   "pynput",
#   "mlx-whisper; sys_platform == 'darwin' and platform_machine == 'arm64'",
#   "faster-whisper; sys_platform != 'darwin' or platform_machine != 'arm64'",
#   "soundcard; sys_platform != 'darwin'",
# ]
# ///
"""copiloto: transcribes your computer's audio live (Meet, Zoom, Teams...) and, at the
press of a key, asks Claude to answer the last question you were asked, grounded in
your own documents.

Usage:  ./copiloto   (or copiloto.cmd on Windows). Settings live in config.toml;
        see config.example.toml.
"""
import os, sys, time, glob, queue, shutil, threading, subprocess, datetime, signal, platform, tomllib
os.environ.setdefault("PYTHONWARNINGS", "ignore")  # inherited by multiprocessing's resource_tracker
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
APPLE_SILICON = IS_MAC and platform.machine() == "arm64"
if IS_WIN:
    os.system("")  # enables ANSI colors in the classic Windows console

CONFIG_PATH = os.environ.get("COPILOTO_CONFIG", os.path.join(HERE, "config.toml"))
if not os.path.exists(CONFIG_PATH):
    sys.exit(f"Can't find {CONFIG_PATH}. Copy config.example.toml to config.toml and fill it in.")
with open(CONFIG_PATH, "rb") as _f:
    CFG = tomllib.load(_f)
_you, _ctx, _mod, _audio = (CFG.get(k, {}) for k in ("you", "context", "model", "audio"))

MODEL = os.environ.get("COPILOTO_MODEL", _mod.get("api", "claude-haiku-5-5"))
PLAN_MODEL = _mod.get("plan", "haiku")

# ─── Language → transcription model ───
LANGUAGES = {  # ISO 639-1 code → name (used to tell Claude which language to answer in)
    "es": "Spanish", "en": "English", "pt": "Portuguese", "fr": "French", "it": "Italian",
    "de": "German", "nl": "Dutch", "ca": "Catalan", "pl": "Polish", "ru": "Russian",
    "uk": "Ukrainian", "tr": "Turkish", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
    "yue": "Cantonese", "hi": "Hindi", "ar": "Arabic", "he": "Hebrew", "th": "Thai",
    "vi": "Vietnamese", "id": "Indonesian", "sv": "Swedish", "da": "Danish", "no": "Norwegian",
    "fi": "Finnish", "cs": "Czech", "el": "Greek", "ro": "Romanian", "hu": "Hungarian",
}
# The same Whisper models under their name for each engine: MLX (Apple Silicon) and
# faster-whisper (Linux, Windows, Intel Macs).
WHISPER_MODELS = {
    "turbo":    ("mlx-community/whisper-large-v3-turbo", "large-v3-turbo"),    # multilingual, default
    "large":    ("mlx-community/whisper-large-v3-mlx", "large-v3"),            # where turbo is weaker
    "en":       ("mlx-community/distil-whisper-large-v3", "distil-large-v3"),  # English only, faster
    "small":    ("mlx-community/whisper-small-mlx", "small"),                  # light, multilingual
    "small.en": ("mlx-community/whisper-small.en-mlx", "small.en"),            # light, English only
}
TURBO_WEAK = {"th", "yue"}  # languages where large-v3-turbo loses noticeably to large-v3

ENGINE = os.environ.get("COPILOTO_ENGINE", _audio.get("engine", "auto"))
if ENGINE == "auto":
    ENGINE = "mlx" if APPLE_SILICON else "faster-whisper"
LANG = os.environ.get("COPILOTO_LANGUAGE", _audio.get("language", "en")).lower()
WHISPER_LANG = None if LANG == "auto" else LANG  # None = Whisper detects the language
LANG_NAME = LANGUAGES.get(LANG, LANG)


def pick_whisper(lang: str, light: bool) -> str:
    if light:
        key = "small.en" if lang == "en" else "small"
    elif lang == "en":
        key = "en"
    elif lang in TURBO_WEAK:
        key = "large"
    else:
        key = "turbo"  # also for "auto"
    mlx_name, fw_name = WHISPER_MODELS[key]
    return mlx_name if ENGINE == "mlx" else fw_name


def has_cuda() -> bool:
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


CUDA = ENGINE == "faster-whisper" and has_cuda()
# light = "auto": small models when transcribing on CPU (large ones fall behind real time there)
_light = _audio.get("light", "auto")
LIGHT = (ENGINE == "faster-whisper" and not CUDA) if _light == "auto" else bool(_light)
_w = os.environ.get("COPILOTO_WHISPER") or _audio.get("whisper", "auto")
WHISPER = pick_whisper(LANG, LIGHT) if _w == "auto" else _w

SR = 16000
FRAME = 512                      # 32 ms (what Silero VAD expects at 16 kHz)
VAD_MODEL = os.path.join(HERE, "models", "silero_vad.onnx")
VAD_ON = float(os.environ.get("COPILOTO_VAD", "0.5"))   # speech probability that opens a segment
VAD_OFF = 0.35                   # below this counts as silence
MIN_VOICED = 0.5                 # seconds of actual speech needed to send a segment to Whisper
SILENCE_END = 0.7                # seconds of silence that close a segment
MAX_SEG = 12.0                   # max seconds per segment
CONTEXT_SECONDS = _audio.get("context_seconds", 60)  # how much transcript is sent to Claude
FOCUS_SECONDS = _audio.get("focus_seconds", 30)      # final stretch where the question is expected
AUDIOTEE = os.path.join(HERE, "vendor", "audiotee", ".build", "out", "Products", "Release", "audiotee")

DIM, BOLD, CYAN, YEL, RST = "\033[2m", "\033[1m", "\033[36m", "\033[33m", "\033[0m"
# Phrases Whisper makes up over noise or silence (it learned them from video subtitles).
HALLU = ("amara.org", "subtítulos", "gracias por ver", "suscríbete", "www.", "thanks for watching",
         "subscribe", "legendas", "sous-titres", "untertitel", "sottotitoli")
# dropped when they are the ENTIRE segment
HALLU_EXACT = {"thank you", "thanks", "you", "bye", "music", "...",              # en
               "gracias", "música", "y", "chau", "adiós",                         # es
               "obrigado", "obrigada",                                            # pt
               "merci", "musique", "grazie", "musica", "danke", "musik"}          # fr / it / de

transcript: list[tuple[float, str]] = []
stopping = threading.Event()
procs: list = []
lock = threading.Lock()
seg_q: queue.Queue = queue.Queue()
flush_evt = threading.Event()
os.makedirs(os.path.join(HERE, "transcripts"), exist_ok=True)
log = open(os.path.join(HERE, "transcripts", f"{datetime.date.today()}.txt"), "a", encoding="utf-8")


# ─── Audio capture ───
def frames_macos():
    """macOS: audiotee (Core Audio taps) writes 16 kHz mono PCM to stdout."""
    if not os.path.exists(AUDIOTEE):
        raise RuntimeError(f"missing {AUDIOTEE}: run ./setup.sh")
    p = subprocess.Popen([AUDIOTEE, "--sample-rate", str(SR)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         start_new_session=True)  # Ctrl+C doesn't reach it: we close it ourselves
    procs.append(p)
    while True:
        raw = p.stdout.read(FRAME * 2)
        if not raw:
            return
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if len(x) == FRAME:
            yield x


def frames_soundcard():
    """Linux (PulseAudio/PipeWire monitor) and Windows (WASAPI loopback): records what
    the default output device is playing."""
    import soundcard as sc
    speaker = sc.default_speaker()
    loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
    print(f"{DIM}[capturing: {speaker.name}]{RST}")
    with loopback.recorder(samplerate=SR, channels=1, blocksize=FRAME) as rec:
        while not stopping.is_set():
            data = rec.record(numframes=FRAME)
            x = data[:, 0] if data.ndim == 2 else data
            if len(x) == FRAME:
                yield x.astype(np.float32)


class Vad:
    """Silero VAD (ONNX, CPU): probability that a 512-sample frame is speech."""
    def __init__(self):
        import onnxruntime as ort
        o = ort.SessionOptions(); o.intra_op_num_threads = 1; o.inter_op_num_threads = 1
        self.s = ort.InferenceSession(VAD_MODEL, sess_options=o, providers=["CPUExecutionProvider"])
        self.state = np.zeros((2, 1, 128), np.float32)
        self.ctx = np.zeros(64, np.float32)
        self.sr = np.array(SR, np.int64)

    def __call__(self, x):
        inp = np.concatenate([self.ctx, x])[None].astype(np.float32)
        p, self.state = self.s.run(None, {"input": inp, "state": self.state, "sr": self.sr})
        self.ctx = x[-64:]
        return float(p[0][0])


def capture():
    """Cuts the audio into segments wherever Silero VAD hears speech. Noise, typing and
    silence never reach Whisper (which makes up "Thank you." over noise)."""
    pre = []                     # ~0.3 s before speech starts, so the first syllable isn't lost
    buf, speaking, silent, voiced = [], False, 0.0, 0.0
    fdur = FRAME / SR
    try:
        vad = Vad()
        source = frames_macos() if IS_MAC else frames_soundcard()
        for x in source:
            prob = vad(x)
            if not speaking:
                pre = (pre + [x])[-10:]
                if prob >= VAD_ON:
                    speaking, silent, voiced = True, 0.0, fdur
                    buf = pre[:]
            else:
                buf.append(x)
                if prob >= VAD_OFF:
                    silent = 0.0
                    voiced += fdur
                else:
                    silent += fdur
            dur = len(buf) * fdur
            force = flush_evt.is_set()
            if speaking and (silent >= SILENCE_END or dur >= MAX_SEG or force):
                if voiced >= MIN_VOICED:
                    seg_q.put((time.time(), np.concatenate(buf)))
                buf, pre, speaking, silent, voiced = [], [], False, 0.0, 0.0
            if force:
                flush_evt.clear()
                seg_q.put(None)  # marker: "everything pending is queued"
    except Exception as e:
        if not stopping.is_set():
            print(f"{YEL}Audio capture failed: {e}{RST}")
    if not stopping.is_set():
        hint = "macOS asks for permission to record system audio" if IS_MAC else \
               "check that an output device is active"
        print(f"{YEL}Audio capture stopped ({hint}).{RST}")
        os._exit(1)


# ─── Transcription ───
def make_transcriber():
    """Returns (fn(audio float32 16 kHz) -> text, where it runs), using MLX or faster-whisper."""
    if ENGINE == "mlx":
        import mlx_whisper

        def run(audio):
            r = mlx_whisper.transcribe(audio, path_or_hf_repo=WHISPER, language=WHISPER_LANG,
                                       condition_on_previous_text=False, temperature=0.0)
            return r["text"]
        return run, "Apple GPU"

    from faster_whisper import WhisperModel
    device, compute = ("cuda", "float16") if CUDA else ("cpu", "int8")
    model = WhisperModel(WHISPER, device=device, compute_type=compute,
                         cpu_threads=max(2, (os.cpu_count() or 4) // 2))

    def run(audio):
        # beam 5: with greedy decoding (beam 1) the small models drop whole sentences
        segs, _ = model.transcribe(audio, language=WHISPER_LANG, beam_size=5,
                                   condition_on_previous_text=False, temperature=0.0)
        return "".join(s.text for s in segs)
    if not CUDA and not LIGHT:
        print(f"{YEL}[large model on CPU: if transcription lags, set light = \"auto\" in config.toml]{RST}")
    return run, "NVIDIA GPU" if CUDA else "CPU"


def transcribe(done_evt: threading.Event):
    run, where = make_transcriber()
    run(np.zeros(SR, dtype=np.float32))  # warm-up (downloads the model the first time)
    print(f"{DIM}[whisper ready · {WHISPER.split('/')[-1]} on {where} · "
          f"language: {LANG_NAME if WHISPER_LANG else 'auto-detect'}]{RST}")
    while True:
        item = seg_q.get()
        if item is None:
            done_evt.set()
            continue
        ts, audio = item
        if len(audio) < SR * 0.4:
            continue
        text = run(audio).strip()
        if (not text or any(h in text.lower() for h in HALLU)
                or text.lower().strip(" .!¡?¿") in HALLU_EXACT):
            continue
        with lock:
            transcript.append((ts, text))
        hhmm = time.strftime("%H:%M:%S", time.localtime(ts))
        print(f"{DIM}{hhmm}{RST} {text}")
        log.write(f"{hhmm} {text}\n"); log.flush()


# ─── Context and prompt ───
def load_docs() -> str:
    """Builds the context: `git pull` on every repo in [context].refresh, then reads every
    file in [context].files (accepts ~ and globs such as docs/**/*.md)."""
    for repo in _ctx.get("refresh", []):
        repo = os.path.expanduser(repo)
        r = subprocess.run(["git", "-C", repo, "pull", "-q", "--ff-only"], capture_output=True, text=True, timeout=20)
        when = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%cr"], capture_output=True, text=True).stdout.strip()
        state = "updated" if r.returncode == 0 else "NOT updated (git pull failed)"
        print(f"{DIM}[{os.path.basename(repo)}: {state} · last commit {when}]{RST}")
    parts, total = [], 0
    for pattern in _ctx.get("files", []):
        paths = sorted(glob.glob(os.path.expanduser(pattern), recursive=True))
        if not paths:
            print(f"{YEL}[context] nothing matched: {pattern}{RST}")
        for path in paths:
            if os.path.isfile(path):
                text = open(path, encoding="utf-8", errors="replace").read()
                total += len(text)
                parts.append(f"<doc path=\"{path}\">\n{text}\n</doc>")
    print(f"{DIM}[context: {len(parts)} files · ~{total // 4000}k tokens]{RST}")
    return "\n\n".join(parts)


def build_system_instr() -> str:
    name = _you.get("name", "the user")
    other = _you.get("counterpart", "the other person")
    situation = _you.get("situation", "They are on a video call answering questions.")
    tone = _you.get("tone", "Natural and direct, like someone who knows the topic well talking, not like written text.")
    lang_rule = (f"Answer in {LANG_NAME}, the language of the call" if WHISPER_LANG
                 else "Answer in the same language the question was asked in")
    instr = f"""You write what {name} has to SAY OUT LOUD, right now, to answer {other} on a video \
call. Situation: {situation.strip()}

You get the automatic transcript (with recognition errors) of what was said last. Answer ONLY {other}'s \
LAST question. If earlier questions appear in the transcript, they were already answered: ignore them.

How it must sound: like {name} speaking. {tone.strip()} Short sentences that can be read and said \
in one go.

Write DIRECTLY what to say: no introduction ("Here's the answer…"), no quotation marks around it, and \
don't refer to {name} in the third person.

Forbidden: bullet points, bold, headings, backticks, "It's important to note", "In summary", AI jargon, \
citing document sections. No filler.

Format: a single paragraph of 2 to 4 sentences (about 70 words max) that opens with the direct answer. \
Only if it really helps, a second line starting with "If they push back:" (translated into the answer's \
language) and one more sentence.

Content: base it on the context documents below. Don't make up facts; if something isn't there, answer \
conceptually without claiming things you don't know.

Language: {lang_rule}, even if the documents or these instructions are in another language."""
    if _ctx.get("notes"):
        instr += "\n\nNotes about the context: " + _ctx["notes"].strip()
    if _you.get("example"):
        instr += "\n\nExample of the tone:\n" + _you["example"].strip()
    return instr


SYSTEM_INSTR = build_system_instr()

# Recent Claude models think by default (adaptive thinking) and those tokens count
# toward max_tokens: to answer fast we turn it off. If the API rejects that, we fall
# back to effort "low".
API_EXTRA = {"thinking": {"type": "disabled"}}


def make_client():
    import anthropic
    client = anthropic.Anthropic()
    system = [
        {"type": "text", "text": SYSTEM_INSTR},
        {"type": "text", "text": "Context documents:\n\n" + load_docs(),
         "cache_control": {"type": "ephemeral", "ttl": "1h"}},
    ]
    return client, system


SYS_FILE = os.path.join(HERE, ".system-prompt.txt")


def cli_args():
    claude = shutil.which("claude")
    if not claude:
        sys.exit("No ANTHROPIC_API_KEY and no `claude` CLI found: set one of them up (see README).")
    return [claude, "-p", "--model", PLAN_MODEL, "--system-prompt-file", SYS_FILE, "--tools", "",
            "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
            "--no-session-persistence", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages"]


def stream_cli(prompt):
    """Uses your Claude plan (no API key) through the Claude Code CLI."""
    import json
    p = subprocess.Popen(cli_args(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", cwd=HERE)
    p.stdin.write(prompt); p.stdin.close()  # via stdin: a prompt starting with "-" isn't parsed as a flag
    for line in p.stdout:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "stream_event":
            e = ev.get("event", {})
            if e.get("type") == "content_block_delta" and e["delta"].get("type") == "text_delta":
                yield e["delta"]["text"]
    if p.wait() != 0:
        yield f"\n[claude CLI error: {p.stderr.read()[-300:]}]"


# ─── Asking ───
history: list[tuple[str, str]] = []  # (request, answer) for this session


def ask(client, system, done_evt, mine: str = ""):
    """Without `mine`: answers the last question heard. With `mine`: your own follow-up."""
    t0 = time.time()
    if not mine:
        done_evt.clear(); flush_evt.set()
        done_evt.wait(timeout=6)  # wait for whatever was being said to be transcribed
    with lock:
        recent = [(ts, t) for ts, t in transcript if ts >= time.time() - CONTEXT_SECONDS] or transcript[-3:]
    if not recent and not mine:
        print(f"{YEL}Nothing transcribed yet.{RST}"); return
    cut = time.time() - FOCUS_SECONDS
    fmt = lambda ts, t: f"[{time.strftime('%H:%M:%S', time.localtime(ts))}] {t}"
    before = "\n".join(fmt(ts, t) for ts, t in recent if ts < cut)
    last = "\n".join(fmt(ts, t) for ts, t in recent if ts >= cut) or (fmt(*recent[-1]) if recent else "")
    if mine:
        name = _you.get("name", "the user")
        prev = "".join(f"--- Previous request ---\n{q}\n--- Your answer ---\n{a}\n\n" for q, a in history[-2:])
        prompt = (prev + (f"Last thing heard on the call:\n{before}\n{last}\n\n" if recent else "")
                  + f"FOLLOW-UP FROM {name.upper()} (not from {_you.get('counterpart', 'the other person')}; "
                  + f"answer {name} directly, same tone, no bullet points):\n{mine}")
        label = mine
    else:
        prompt = ((f"Earlier context (last minute):\n{before}\n\n" if before else "")
                  + f"LAST {FOCUS_SECONDS} SECONDS (the question is here):\n{last}\n\n"
                  + f"Answer the question from the last {FOCUS_SECONDS} seconds.")
        label = "Last question:\n" + last
    answer = []
    print(f"\n{CYAN}{BOLD}━━━ Claude ({MODEL if client else PLAN_MODEL + ' via plan'}) ━━━{RST}{CYAN}")
    first = None
    if client:
        cm = client.messages.stream(model=MODEL, max_tokens=2000, system=system,
                                    messages=[{"role": "user", "content": prompt}],
                                    extra_body=API_EXTRA)
        s = cm.__enter__(); chunks = s.text_stream
    else:
        cm, chunks = None, stream_cli(prompt)
    try:
        for chunk in chunks:
            if first is None:
                first = time.time() - t0
            answer.append(chunk)
            sys.stdout.write(chunk); sys.stdout.flush()
    finally:
        history.append((label, "".join(answer)))
        if cm:
            try:
                fm = s.get_final_message()
                if not answer:
                    print(f"{YEL}[empty answer · stop_reason={fm.stop_reason} · "
                          f"blocks={[b.type for b in fm.content]}]{RST}", end="")
            except Exception:
                pass
            cm.__exit__(None, None, None)
    print(f"{RST}\n{DIM}(first token {first or 0:.1f}s · total {time.time()-t0:.1f}s){RST}")
    print(f"{CYAN}━━━━━━━━━━━━━━━━━━━━━━━━{RST}\n")


def shutdown(*_):
    stopping.set()
    for p in procs:
        p.terminate()
    print(f"\n{DIM}Bye. Transcript saved to {log.name}{RST}")
    log.close()
    sys.stdout.flush()
    os._exit(0)  # exits without tracebacks or warnings from the threads


def warm_up(client, system):
    """Checks the API settings and fills the prompt cache (documents stay cached for 1 h)."""
    global API_EXTRA
    if client is None:
        for _ in stream_cli("Reply only: ok"):
            pass
        print(f"{DIM}[Claude ready]{RST}")
        return
    import anthropic
    try:
        client.messages.create(model=MODEL, max_tokens=5, extra_body=API_EXTRA,
                               messages=[{"role": "user", "content": "ok"}])
    except anthropic.BadRequestError as e:
        print(f"{DIM}[thinking off not accepted ({str(e)[:80]}); using effort low]{RST}")
        API_EXTRA = {"output_config": {"effort": "low"}}
    try:
        client.messages.create(model=MODEL, max_tokens=1, system=system, extra_body=API_EXTRA,
                               messages=[{"role": "user", "content": "ok"}])
        print(f"{DIM}[Claude cache ready]{RST}")
    except Exception as e:
        print(f"{YEL}1 h cache failed ({e}); trying the 5 min one{RST}")
        system[1]["cache_control"] = {"type": "ephemeral"}
        try:
            client.messages.create(model=MODEL, max_tokens=1, system=system, extra_body=API_EXTRA,
                                   messages=[{"role": "user", "content": "ok"}])
            print(f"{DIM}[Claude cache ready]{RST}")
        except Exception as e2:
            print(f"{YEL}Claude error: {e2}{RST}")


def main():
    signal.signal(signal.SIGINT, shutdown)
    try:
        os.nice(10)  # low priority: your demo and browser come first
    except (AttributeError, OSError):
        pass  # Windows has no nice()
    done_evt = threading.Event()
    threading.Thread(target=capture, daemon=True).start()
    threading.Thread(target=transcribe, args=(done_evt,), daemon=True).start()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        with open(SYS_FILE, "w", encoding="utf-8") as f:
            f.write(SYSTEM_INSTR + "\n\nContext documents:\n\n" + load_docs())
        print(f"{DIM}[no API key: using your Claude plan via `claude -p --model {PLAN_MODEL}`]{RST}")
        client = system = None
    else:
        client, system = make_client()
    warm_up(client, system)

    busy = threading.Lock()

    def trigger(mine=""):
        if not busy.acquire(blocking=False):
            return
        try:
            ask(client, system, done_evt, mine)
        except Exception as e:
            print(f"{YEL}Error: {e}{RST}")
        finally:
            busy.release()

    try:
        from pynput import keyboard
        keyboard.GlobalHotKeys({"<ctrl>+<alt>+<space>": lambda: threading.Thread(target=trigger).start()}).start()
        hk = " or Ctrl+Alt+Space (global)"
    except Exception:
        hk = ""  # e.g. Wayland on Linux: Enter in the terminal still works
    print(f"{BOLD}Listening to your computer's audio.{RST}\n"
          f"  {BOLD}Enter{RST} (empty){hk} → answers the last question you were asked\n"
          f"  {BOLD}type something + Enter{RST} → your own follow-up (it remembers its last answers)\n"
          f"  Ctrl+C quits.\n")
    for line in sys.stdin:
        trigger(line.strip())
    shutdown()


if __name__ == "__main__":
    main()
