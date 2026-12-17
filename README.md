# copiloto

![macOS](https://img.shields.io/badge/macOS_14.2+-000000?style=flat-square&logo=apple&logoColor=white)
![Apple Silicon](https://img.shields.io/badge/Apple_Silicon-555555?style=flat-square&logo=apple&logoColor=white)
![Python](https://img.shields.io/badge/Python_3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![Swift](https://img.shields.io/badge/Swift-F05138?style=flat-square&logo=swift&logoColor=white)
![Claude](https://img.shields.io/badge/Claude-D97757?style=flat-square&logo=anthropic&logoColor=white)
![Whisper](https://img.shields.io/badge/Whisper_·_MLX-412991?style=flat-square&logo=openai&logoColor=white)
![Silero VAD](https://img.shields.io/badge/Silero_VAD-00A67E?style=flat-square)
![uv](https://img.shields.io/badge/uv-DE5FE9?style=flat-square&logo=uv&logoColor=white)
![Licencia MIT](https://img.shields.io/badge/licencia-MIT-yellow?style=flat-square)

Un asistente para videollamadas que corre en tu Mac. Transcribe en vivo lo que se
escucha en la llamada (Meet, Zoom, Teams o cualquier otra app) y, cuando tocás una
tecla, le pide a Claude que responda **la última pregunta que te hicieron**. La
respuesta sale con **tu** tono, lista para decirla en voz alta, y se basa en **tus**
documentos.

```
18:20:06 Una alternativa ahí es validar el token en forma centralizada, ¿no?
18:20:19 ¿Por qué lo validan en cada servicio?

━━━ Claude (claude-haiku-5-5) ━━━
Porque así cada servicio no depende de que el gateway esté bien configurado. O sea,
si alguien llega directo al servicio igual lo frena. El costo es repetir la
validación, pero es una librería compartida y no agrega casi nada de latencia.
(primer token 0.9s · total 2.1s)
```

## Cómo funciona

```
audio del sistema ──► Silero VAD ──► Whisper (MLX, local) ──► transcripción
   (audiotee)        ¿es voz?          en la GPU de tu Mac          │
                                                                    ▼
                         tecla ──► últimos 60 s + tus documentos ──► Claude ──► respuesta
```

- **Captura** el audio que sale por tus parlantes con [audiotee] (Core Audio taps). No
  usa tu micrófono y no hace falta instalar drivers como BlackHole.
- **Filtra el ruido** con [Silero VAD]: a Whisper solo le llega audio con voz. Sin este
  paso, Whisper inventa "Gracias." o "Música" sobre el silencio y ocupa la GPU para nada.
- **Transcribe en tu máquina** con Whisper sobre [MLX], eligiendo el mejor modelo para
  el idioma de la llamada. El audio no sale de tu Mac.
- **Responde** con Claude cuando se lo pedís. Va solo el texto de los últimos segundos,
  junto con tus documentos de contexto (cacheados, así que no frenan cada respuesta).
- **Es liviano**: mientras nadie habla, consume menos del 1% de CPU, y corre con
  prioridad baja para no trabar lo que estés mostrando.

## Requisitos

- macOS 14.2 o posterior, con Apple Silicon (M1 en adelante).
- [uv] (`brew install uv`) y las herramientas de línea de comandos de Xcode
  (`xcode-select --install`, para compilar audiotee).
- Una de estas dos cosas:
  - una **API key de Anthropic** (`ANTHROPIC_API_KEY`): es lo más rápido, la primera
    palabra llega en ~1 s; o
  - un **plan de Claude** con [Claude Code] instalado y con la sesión iniciada: usa
    `claude -p` y la primera palabra llega en ~2 s.

## Instalación

```bash
git clone <este repo> copiloto
cd copiloto
./setup.sh        # compila audiotee, baja Silero VAD, instala dependencias, crea config.toml
```

La primera vez que arranca descarga el modelo de Whisper que corresponda a tu idioma
(~1,6 GB para castellano, ver [Idiomas](#idiomas)).

## Darle contexto

Este paso es el que más importa: Claude responde **solo** con lo que le des. Todo se
configura en `config.toml`, que es personal y no se sube al repo. Hay un ejemplo
completo en [`config.example.toml`](config.example.toml).

### 1. Tus documentos: `[contexto].archivos`

Listá los archivos que Claude tiene que conocer. Aceptan `~` y globs (`**` busca en
todas las subcarpetas):

```toml
[contexto]
archivos = [
  "~/proyectos/mi-proyecto/README.md",
  "~/proyectos/mi-proyecto/docs/**/*.md",
  "~/Documentos/notas-entrevista.md",
]
```

- **Qué sirve:** cualquier archivo de texto, como Markdown, código, el texto de tus
  slides, notas, un guion o un CV en `.md`. Los PDF y los `.docx` no se leen
  directamente: exportalos a texto o Markdown primero.
- **Cuánto poner:** lo que necesites. Entra cómodo hasta unos 150k tokens (~600 KB
  de texto). Al arrancar te muestra cuántos archivos cargó y cuántos tokens suman, y
  te avisa en amarillo si algún patrón no encontró nada.
- **Qué rinde más:** un archivo corto con *tus* respuestas a las preguntas que
  esperás. Claude lo usa casi textual y suena a vos.

### 2. Documentos que siguen cambiando: `[contexto].actualizar`

Si tus slides o docs viven en un repo git que se sigue editando, listalo acá. Al
arrancar se hace `git pull` y te muestra cuándo fue el último commit. Igual tenés que
poner los archivos en `archivos`.

```toml
actualizar = ["~/proyectos/mis-slides"]
```

El contexto se lee **una sola vez, al arrancar**. Si cambiaste algo, reiniciá
(Ctrl+C y `./copiloto`).

### 3. Cómo usar el contexto: `[contexto].notas`

Indicaciones libres para Claude sobre tus documentos, por ejemplo qué priorizar o qué
es cada archivo:

```toml
notas = "slides.md es lo que se presenta: si choca con los docs, priorizá slides.md."
```

### 4. Quién sos y cómo hablás: `[persona]`

Claude escribe lo que **vos** vas a decir, así que describite:

| Campo | Para qué sirve |
|---|---|
| `nombre` | Tu nombre: Claude te escribe a vos. |
| `interlocutor` | A quién le respondés ("la entrevistadora", "el profesor", "el cliente"). |
| `situacion` | Qué está pasando, en dos o tres líneas. |
| `tono` | Cómo hablás: registro, persona gramatical, muletillas. |
| `ejemplo` | Un párrafo escrito como lo dirías vos. **Es lo que más ayuda a clavar el tono.** |

## Idiomas

Se configura en `[audio].idioma` con el código del idioma de la llamada (`es`, `en`,
`pt`, `fr`, `de`, `it`, `ja`, … cualquiera de los ~100 que soporta Whisper), o con
`"auto"` para que lo detecte solo. Claude responde en ese mismo idioma, aunque tus
documentos estén en otro.

Con `whisper = "auto"` (el valor por defecto), el modelo de transcripción se elige
según el idioma:

| Idioma | Modelo | Por qué |
|---|---|---|
| Inglés (`en`) | [`distil-whisper-large-v3`][distil] | Solo inglés: más rápido que turbo, con precisión parecida. |
| Tailandés (`th`), cantonés (`yue`) | [`whisper-large-v3`][large] | Turbo pierde bastante precisión en estos idiomas. |
| Todos los demás y `"auto"` | [`whisper-large-v3-turbo`][Whisper large-v3-turbo] | El mejor equilibrio entre velocidad y precisión multilingüe. |
| Cualquiera, con `liviano = true` | [`whisper-small`][small] (o [`small.en`][small-en] para inglés) | Para máquinas justas. Entiende peor. |

Si preferís otro, poné su nombre de Hugging Face en `whisper`, o usá la variable
`COPILOTO_WHISPER`. Cada modelo se descarga la primera vez que se usa (entre 0,5 y 3 GB).

Con un idioma fijo, todo lo que se escuche se transcribe *como si fuera* ese idioma:
si en la llamada se mezclan idiomas, usá `"auto"`.

## Uso

```bash
./copiloto                                   # con tu plan de Claude
ANTHROPIC_API_KEY=sk-ant-... ./copiloto      # con API key (más rápido)
```

| Acción | Qué hace |
|---|---|
| **Enter** (vacío) | Responde la última pregunta que se escuchó. |
| **Ctrl+Alt+Espacio** | Lo mismo, desde cualquier ventana. macOS te va a pedir permiso de *Monitoreo de entrada* para la terminal. |
| **escribir algo + Enter** | Repregunta tuya ("decilo en una frase", "¿y por qué no X?"). Recuerda las últimas respuestas. |
| **Ctrl+C** | Sale. La transcripción queda en `transcripciones/AAAA-MM-DD.txt`. |

La primera vez, macOS pide permiso para grabar el audio del sistema: aceptalo.

**Antes de una llamada importante**, hacé una prueba de dos minutos: poné un video con
alguien hablando, tocá Enter y fijate que conteste bien.

### Ajustes

| Variable o campo | Qué cambia |
|---|---|
| `[modelo].api` / `COPILOTO_MODEL` | Modelo con API key (por defecto `claude-haiku-5-5`; `claude-sonnet-5-5` razona mejor y tarda ~1 s más). |
| `[modelo].plan` | Modelo con tu plan (`haiku`, `sonnet`). |
| `[audio].idioma` / `COPILOTO_IDIOMA` | Idioma de la llamada (`es`, `en`, …, o `auto`). Ver [Idiomas](#idiomas). |
| `[audio].whisper` / `COPILOTO_WHISPER` | Modelo de transcripción (`auto` lo elige según el idioma). |
| `[audio].liviano` | `true` usa modelos chicos para máquinas justas. |
| `[audio].contexto_segundos`, `foco_segundos` | Cuánta transcripción se manda y en qué tramo final se busca la pregunta. |
| `COPILOTO_VAD` | Sensibilidad del detector de voz (0,5 por defecto; bajalo si se pierde voces bajas). |
| `COPILOTO_CONFIG` | Ruta a otro archivo de configuración. |

## Privacidad

- El audio **no sale de tu Mac**: la transcripción es local.
- A Claude solo se manda texto: los últimos segundos de transcripción y tus documentos.
- La transcripción se guarda en `transcripciones/`, que no se sube al repo.
- Vas a transcribir a otras personas. Avisales, y respetá las reglas de donde lo uses
  (en un examen o una entrevista, por ejemplo, puede no estar permitido).

## Licencias

copiloto se distribuye bajo la licencia **MIT**: ver [`LICENSE`](LICENSE).

No incluye código ni modelos de terceros. `setup.sh` los descarga, cada uno con su
propia licencia:

| Componente | Uso | Licencia |
|---|---|---|
| [audiotee] | Captura del audio del sistema | MIT |
| [Silero VAD] | Detección de voz | MIT |
| [MLX Whisper][MLX] | Transcripción en Apple Silicon | MIT |
| Modelos [Whisper][Whisper large-v3-turbo] y [Distil-Whisper][distil] | Transcripción | MIT |
| [ONNX Runtime] | Corre Silero VAD | MIT |
| [pynput] | Atajo de teclado global | LGPL-3.0 |
| [Anthropic Python SDK] | Cliente de Claude | MIT |

El uso de Claude se rige por los términos de Anthropic.

[audiotee]: https://github.com/makeusabrew/audiotee
[Silero VAD]: https://github.com/snakers4/silero-vad
[MLX]: https://github.com/ml-explore/mlx-examples/tree/main/whisper
[Whisper large-v3-turbo]: https://huggingface.co/mlx-community/whisper-large-v3-turbo
[distil]: https://huggingface.co/mlx-community/distil-whisper-large-v3
[large]: https://huggingface.co/mlx-community/whisper-large-v3-mlx
[small]: https://huggingface.co/mlx-community/whisper-small-mlx
[small-en]: https://huggingface.co/mlx-community/whisper-small.en-mlx
[ONNX Runtime]: https://github.com/microsoft/onnxruntime
[pynput]: https://github.com/moses-palmer/pynput
[Anthropic Python SDK]: https://github.com/anthropics/anthropic-sdk-python
[uv]: https://docs.astral.sh/uv/
[Claude Code]: https://claude.com/claude-code
