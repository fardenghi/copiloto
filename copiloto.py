# /// script
# requires-python = ">=3.11"
# dependencies = ["mlx-whisper", "anthropic", "numpy", "pynput", "onnxruntime"]
# ///
"""copiloto: transcribe en vivo el audio de tu Mac (Meet, Zoom, Teams...) y, con una
tecla, le pide a Claude que responda la última pregunta que te hicieron, usando tus
propios documentos como contexto.

Uso:  ./copiloto            (configuración en config.toml; ver config.example.toml)
"""
import os, sys, time, glob, queue, threading, subprocess, datetime, signal, tomllib
os.environ.setdefault("PYTHONWARNINGS", "ignore")  # lo hereda el resource_tracker: sin aviso de semáforos al salir
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("COPILOTO_CONFIG", os.path.join(HERE, "config.toml"))
if not os.path.exists(CONFIG_PATH):
    sys.exit(f"No encuentro {CONFIG_PATH}. Copiá config.example.toml a config.toml y completalo.")
with open(CONFIG_PATH, "rb") as _f:
    CFG = tomllib.load(_f)
_persona, _ctx, _mod, _audio = (CFG.get(k, {}) for k in ("persona", "contexto", "modelo", "audio"))

AUDIOTEE = os.path.join(HERE, "vendor", "audiotee", ".build", "out", "Products", "Release", "audiotee")
MODEL = os.environ.get("COPILOTO_MODEL", _mod.get("api", "claude-haiku-5-5"))
PLAN_MODEL = _mod.get("plan", "haiku")

# ─── Idioma → modelo de transcripción ───
IDIOMAS = {  # código ISO 639-1 → nombre (para decirle a Claude en qué idioma responder)
    "es": "español", "en": "inglés", "pt": "portugués", "fr": "francés", "it": "italiano",
    "de": "alemán", "nl": "neerlandés", "ca": "catalán", "pl": "polaco", "ru": "ruso",
    "uk": "ucraniano", "tr": "turco", "ja": "japonés", "ko": "coreano", "zh": "chino",
    "yue": "cantonés", "hi": "hindi", "ar": "árabe", "he": "hebreo", "th": "tailandés",
    "vi": "vietnamita", "id": "indonesio", "sv": "sueco", "da": "danés", "no": "noruego",
    "fi": "finlandés", "cs": "checo", "el": "griego", "ro": "rumano", "hu": "húngaro",
}
W_TURBO = "mlx-community/whisper-large-v3-turbo"        # multilingüe: rápido y preciso (por defecto)
W_LARGE = "mlx-community/whisper-large-v3-mlx"          # multilingüe completo: mejor donde turbo flojea
W_EN = "mlx-community/distil-whisper-large-v3"          # solo inglés: más rápido que turbo, misma precisión
W_SMALL = "mlx-community/whisper-small-mlx"             # liviano multilingüe
W_SMALL_EN = "mlx-community/whisper-small.en-mlx"       # liviano, solo inglés
TURBO_FLOJO = {"th", "yue"}  # idiomas donde large-v3-turbo pierde bastante contra large-v3


def elegir_whisper(idioma: str, liviano: bool) -> str:
    if liviano:
        return W_SMALL_EN if idioma == "en" else W_SMALL
    if idioma == "en":
        return W_EN
    if idioma in TURBO_FLOJO:
        return W_LARGE
    return W_TURBO  # también para "auto"


LANG = os.environ.get("COPILOTO_IDIOMA", _audio.get("idioma", "es")).lower()
WHISPER_LANG = None if LANG == "auto" else LANG  # None = Whisper detecta el idioma solo
_w = os.environ.get("COPILOTO_WHISPER") or _audio.get("whisper", "auto")
WHISPER = elegir_whisper(LANG, bool(_audio.get("liviano", False))) if _w == "auto" else _w
NOMBRE_IDIOMA = IDIOMAS.get(LANG, LANG)
SR = 16000
FRAME = 512                      # 32 ms (lo que pide Silero VAD a 16 kHz)
VAD_MODEL = os.path.join(HERE, "modelos", "silero_vad.onnx")
VAD_ON = float(os.environ.get("COPILOTO_VAD", "0.5"))   # prob. de voz que abre un segmento
VAD_OFF = 0.35                   # por debajo de esto cuenta como silencio
MIN_VOICED = 0.5                 # s de voz real mínimos para mandar a Whisper
SILENCE_END = 0.7                # s de silencio que cierran un segmento
MAX_SEG = 12.0                   # s máximos por segmento
CONTEXT_SECONDS = _audio.get("contexto_segundos", 60)  # cuánta transcripción mandar a Claude
FOCUS_SECONDS = _audio.get("foco_segundos", 30)        # tramo final donde casi seguro está la pregunta

DIM, BOLD, CYAN, YEL, RST = "\033[2m", "\033[1m", "\033[36m", "\033[33m", "\033[0m"
# Frases que Whisper inventa sobre ruido o silencio (las aprendió de subtítulos de videos).
HALLU = ("amara.org", "subtítulos", "gracias por ver", "suscríbete", "www.", "thanks for watching",
         "subscribe", "legendas", "sous-titres", "untertitel", "sottotitoli")
# si el texto ENTERO es una de estas, se descarta
HALLU_EXACT = {"gracias", "música", "y", "...", "chau", "adiós",                # es
               "thank you", "thanks", "you", "bye", "music",                  # en
               "obrigado", "obrigada", "música",                              # pt
               "merci", "musique", "grazie", "musica", "danke", "musik"}      # fr / it / de

transcript: list[tuple[float, str]] = []
stopping = threading.Event()
procs: list = []
lock = threading.Lock()
seg_q: queue.Queue = queue.Queue()
flush_evt = threading.Event()
os.makedirs(os.path.join(HERE, "transcripciones"), exist_ok=True)
log = open(os.path.join(HERE, "transcripciones", f"{datetime.date.today()}.txt"), "a")


class Vad:
    """Silero VAD (ONNX, CPU): probabilidad de que un cuadro de 512 muestras sea voz."""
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
    """Lee PCM de audiotee y corta segmentos donde Silero VAD detecta voz.
    Ruido, teclado o silencio no llegan a Whisper (que sobre ruido inventa "Gracias.")."""
    vad = Vad()
    p = subprocess.Popen([AUDIOTEE, "--sample-rate", str(SR)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         start_new_session=True)  # el Ctrl+C no le llega: lo cerramos nosotros
    procs.append(p)
    pre = []                     # ~0.3 s antes de que arranque la voz, para no comerse la primera sílaba
    buf, speaking, silent, voiced = [], False, 0.0, 0.0
    fdur = FRAME / SR
    while True:
        raw = p.stdout.read(FRAME * 2)
        if not raw:
            if stopping.is_set():
                return
            print(f"{YEL}audiotee terminó (¿falta el permiso de grabar audio del sistema?){RST}")
            os._exit(1)
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if len(x) < FRAME:
            continue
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
            seg_q.put(None)  # marca: "ya está todo encolado"


def transcribe(done_evt: threading.Event):
    import mlx_whisper
    # precarga del modelo
    mlx_whisper.transcribe(np.zeros(SR, dtype=np.float32), path_or_hf_repo=WHISPER, language=WHISPER_LANG)
    print(f"{DIM}[whisper listo · {WHISPER.split('/')[-1]} · idioma: {NOMBRE_IDIOMA if WHISPER_LANG else 'automático'}]{RST}")
    while True:
        item = seg_q.get()
        if item is None:
            done_evt.set()
            continue
        ts, audio = item
        if len(audio) < SR * 0.4:
            continue
        r = mlx_whisper.transcribe(audio, path_or_hf_repo=WHISPER, language=WHISPER_LANG,
                                   condition_on_previous_text=False, temperature=0.0)
        text = r["text"].strip()
        if (not text or any(h in text.lower() for h in HALLU)
                or text.lower().strip(" .!¡?¿") in HALLU_EXACT):
            continue
        with lock:
            transcript.append((ts, text))
        hhmm = time.strftime("%H:%M:%S", time.localtime(ts))
        print(f"{DIM}{hhmm}{RST} {text}")
        log.write(f"{hhmm} {text}\n"); log.flush()


def load_docs() -> str:
    """Arma el contexto: `git pull` de los repos de [contexto].actualizar y lectura de
    todos los archivos de [contexto].archivos (acepta ~ y globs como docs/**/*.md)."""
    for repo in _ctx.get("actualizar", []):
        repo = os.path.expanduser(repo)
        r = subprocess.run(["git", "-C", repo, "pull", "-q", "--ff-only"], capture_output=True, text=True, timeout=20)
        when = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%cr"], capture_output=True, text=True).stdout.strip()
        estado = "actualizado" if r.returncode == 0 else "SIN actualizar (git pull falló)"
        print(f"{DIM}[{os.path.basename(repo)}: {estado} · último commit {when}]{RST}")
    parts, total = [], 0
    for pattern in _ctx.get("archivos", []):
        paths = sorted(glob.glob(os.path.expanduser(pattern), recursive=True))
        if not paths:
            print(f"{YEL}[contexto] no encontré nada para: {pattern}{RST}")
        for path in paths:
            if os.path.isfile(path):
                text = open(path, errors="replace").read()
                total += len(text)
                parts.append(f"<doc path=\"{path}\">\n{text}\n</doc>")
    print(f"{DIM}[contexto: {len(parts)} archivos · ~{total // 4000}k tokens]{RST}")
    return "\n\n".join(parts)


def build_system_instr() -> str:
    nombre = _persona.get("nombre", "la persona")
    otro = _persona.get("interlocutor", "la otra persona")
    situacion = _persona.get("situacion", "Está en una videollamada respondiendo preguntas.")
    tono = _persona.get("tono", "Natural y directo, como alguien que conoce bien el tema hablando, no como un texto escrito.")
    instr = f"""Le escribís a {nombre} lo que tiene que DECIR EN VOZ ALTA, ya, para contestarle a {otro} en una \
videollamada. Situación: {situacion}

Recibís la transcripción automática (con errores de reconocimiento) de lo último que se dijo. Respondé SOLO \
la ÚLTIMA pregunta de {otro}. Si en la transcripción aparecen preguntas anteriores, ya se contestaron: ignoralas.

Cómo tiene que sonar: como {nombre} hablando. {tono} Frases cortas que se puedan leer y decir de corrido.

Escribí DIRECTAMENTE lo que hay que decir: sin introducción ("Acá va la respuesta…", "Sure, here's…"), sin \
comillas alrededor y sin hablar de {nombre} en tercera persona.

Prohibido: viñetas, negritas, títulos, backticks, "Es importante destacar", "En resumen", jerga de IA, citar \
secciones de documentos. Nada de rellenar.

Formato: un solo párrafo de 2 a 4 oraciones (máximo ~70 palabras) que arranque contestando directo. Si de \
verdad suma, una segunda línea que empiece con "Si repregunta:" (traducido al idioma de la respuesta) y una \
oración más.

Contenido: basate en los documentos de contexto de abajo. No inventes hechos; si algo no está ahí, contestá \
lo conceptual sin afirmar cosas que no sabés.

Idioma: {"respondé en " + NOMBRE_IDIOMA + ", que es el idioma de la llamada" if WHISPER_LANG else "respondé en el mismo idioma en que te hicieron la pregunta"}, aunque los documentos o estas \
instrucciones estén en otro."""
    if _ctx.get("notas"):
        instr += "\n\nNotas sobre el contexto: " + _ctx["notas"].strip()
    if _persona.get("ejemplo"):
        instr += "\n\nEjemplo de tono:\n" + _persona["ejemplo"].strip()
    return instr


SYSTEM_INSTR = build_system_instr()


# Haiku 5.5 piensa por defecto (thinking adaptativo) y esos tokens cuentan en max_tokens:
# para responder rápido lo apagamos. Si la API no lo acepta, caemos a esfuerzo "low".
API_EXTRA = {"thinking": {"type": "disabled"}}


def make_client():
    import anthropic
    client = anthropic.Anthropic()
    system = [
        {"type": "text", "text": SYSTEM_INSTR},
        {"type": "text", "text": "Documentos de contexto:\n\n" + load_docs(),
         "cache_control": {"type": "ephemeral", "ttl": "1h"}},
    ]
    return client, system


SYS_FILE = os.path.join(HERE, ".system-prompt.txt")
CLI_ARGS = ["claude", "-p", "--model", PLAN_MODEL, "--system-prompt-file", SYS_FILE, "--tools", "",
            "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
            "--no-session-persistence", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages"]


def stream_cli(prompt):
    """Usa el plan de Claude (sin API key) a través de la CLI de Claude Code."""
    import json
    p = subprocess.Popen(CLI_ARGS, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, cwd=os.path.dirname(SYS_FILE))
    p.stdin.write(prompt); p.stdin.close()  # por stdin: un prompt que empiece con "-" no se toma como flag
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
        yield f"\n[error de claude CLI: {p.stderr.read()[-300:]}]"


history: list[tuple[str, str]] = []  # (pedido, respuesta) de esta sesión


def ask(client, system, done_evt, mine: str = ""):
    """Sin `mine`: responde la última pregunta que te hicieron. Con `mine`: repregunta tuya."""
    t0 = time.time()
    if not mine:
        done_evt.clear(); flush_evt.set()
        done_evt.wait(timeout=6)  # espera a que se transcriba lo que estaba sonando
    with lock:
        recent = [(ts, t) for ts, t in transcript if ts >= time.time() - CONTEXT_SECONDS] or transcript[-3:]
    if not recent and not mine:
        print(f"{YEL}No hay transcripción todavía.{RST}"); return
    cut = time.time() - FOCUS_SECONDS
    fmt = lambda ts, t: f"[{time.strftime('%H:%M:%S', time.localtime(ts))}] {t}"
    before = "\n".join(fmt(ts, t) for ts, t in recent if ts < cut)
    last = "\n".join(fmt(ts, t) for ts, t in recent if ts >= cut) or (fmt(*recent[-1]) if recent else "")
    if mine:
        prev = "".join(f"--- Pedido anterior ---\n{q}\n--- Tu respuesta ---\n{a}\n\n" for q, a in history[-2:])
        prompt = (prev + (f"Lo último que se escuchó en la llamada:\n{before}\n{last}\n\n" if recent else "")
                  + f"REPREGUNTA DE {_persona.get('nombre', 'quien te usa')} (no de {_persona.get('interlocutor', 'la otra persona')}; respondele a él/ella directo, mismo tono, sin viñetas):\n{mine}")
        label = mine
    else:
        prompt = ((f"Contexto previo (último minuto):\n{before}\n\n" if before else "")
                  + f"ÚLTIMOS 30 SEGUNDOS (acá está la pregunta):\n{last}\n\n"
                  + "Respondé la pregunta de los últimos 30 segundos.")
        label = "Última pregunta:\n" + last
    answer = []
    print(f"\n{CYAN}{BOLD}━━━ Claude ({MODEL if client else PLAN_MODEL + ' vía plan'}) ━━━{RST}{CYAN}")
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
        if cm: cm.__exit__(None, None, None)
    print(f"{RST}\n{DIM}(primer token {first or 0:.1f}s · total {time.time()-t0:.1f}s){RST}")
    print(f"{CYAN}━━━━━━━━━━━━━━━━━━━━━━━━{RST}\n")


def shutdown(*_):
    stopping.set()
    for p in procs:
        p.terminate()
    print(f"\n{DIM}Chau. Transcripción guardada en {log.name}{RST}")
    log.close()
    sys.stdout.flush()
    os._exit(0)  # sale sin tracebacks ni avisos de los hilos


def main():
    signal.signal(signal.SIGINT, shutdown)
    os.nice(10)  # prioridad baja: la demo y el navegador van primero
    done_evt = threading.Event()
    threading.Thread(target=capture, daemon=True).start()
    threading.Thread(target=transcribe, args=(done_evt,), daemon=True).start()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        with open(SYS_FILE, "w") as f:
            f.write(SYSTEM_INSTR + "\n\nDocumentos de contexto:\n\n" + load_docs())
        print(f"{DIM}[sin API key: uso tu plan de Claude vía `claude -p --model {PLAN_MODEL}`]{RST}")
        client = system = None
    else:
        client, system = make_client()
    if client is not None:
        import anthropic
        global API_EXTRA
        try:
            client.messages.create(model=MODEL, max_tokens=5, extra_body=API_EXTRA,
                                   messages=[{"role": "user", "content": "ok"}])
        except anthropic.BadRequestError as e:
            print(f"{DIM}[thinking desactivado no aceptado ({str(e)[:80]}); uso effort low]{RST}")
            API_EXTRA = {"output_config": {"effort": "low"}}
    # calienta el caché de prompt (la doc queda cacheada 1 h)
    try:
        if client is None:
            for _ in stream_cli("Respondé solo: ok"):
                pass
            raise StopIteration
        client.messages.create(model=MODEL, max_tokens=1, system=system, extra_body=API_EXTRA,
                               messages=[{"role": "user", "content": "ok"}])
        print(f"{DIM}[caché de Claude listo]{RST}")
    except StopIteration:
        print(f"{DIM}[Claude listo]{RST}")
    except Exception as e:
        print(f"{YEL}Caché 1h falló ({e}); pruebo con el de 5 min{RST}")
        system[1]["cache_control"] = {"type": "ephemeral"}
        try:
            client.messages.create(model=MODEL, max_tokens=1, system=system, extra_body=API_EXTRA,
                                   messages=[{"role": "user", "content": "ok"}])
            print(f"{DIM}[caché de Claude listo]{RST}")
        except Exception as e2:
            print(f"{YEL}Error con Claude: {e2}{RST}")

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
        hk = " o Ctrl+Alt+Espacio (global)"
    except Exception:
        hk = ""
    print(f"{BOLD}Escuchando el audio del sistema.{RST}\n"
          f"  {BOLD}Enter{RST} vacío{hk} → responde la última pregunta que te hicieron\n"
          f"  {BOLD}escribí algo + Enter{RST} → repregunta tuya (sabe qué te contestó antes)\n"
          f"  Ctrl+C sale.\n")
    for line in sys.stdin:
        trigger(line.strip())
    shutdown()


if __name__ == "__main__":
    main()
