# 2 · Arquitectura técnica

*Actualizado: 4 oct 2026*

Reel Studio es Python puro: un **motor** (`reel_studio.py`), un **servidor local** (`studio_web.py`, solo 127.0.0.1) y una **interfaz web** (`studio.html`) mostrada en una ventana nativa de Windows con pywebview (WebView2 de Edge).

## Cómo fluye el material

```mermaid
flowchart LR
    A[Carpeta de videos y fotos] --> E[Etiquetar<br/>tipo · producto · nota · marcas]
    A --> B[1 · Analizar<br/>Whisper + visión + Jev, 6 a la vez]
    E --> B
    B --> C[(analisis.json)]
    E --> D[(etiquetas.json)]
    C --> P[Planear serie<br/>reparte archivos por formato y producto]
    D --> P
    P --> G[2 · Guiones<br/>glm por reel, 3 a la vez]
    G --> V[Completar voz en off]
    V --> K[Crítico<br/>nota 0-10 y corrección]
    K --> S[(serie.json)]
    S --> U[Pestaña Guion<br/>editar cada reel]
    U --> S
    S --> X[3 · Crear borradores<br/>pyCapCut, uno por reel]
    X --> Y[CapCut: voz Nandez y exportar 1080p]
```

## Archivos del repo

| Archivo | Para qué |
|---|---|
| `ReelStudio.pyw` | Ventana de escritorio (pywebview): diálogo de carpetas, confirma antes de cerrar si hay una tarea |
| `studio_web.py` | Servidor local: estado, tareas en segundo plano, `/media` (reproductor con Range y copias HEVC→H.264), miniaturas, etiquetas, catálogo |
| `studio.html` | Interfaz: 3 pasos, pestañas Etiquetar · Tomas · Guion · Registro, reproductor con marcas |
| `reel_studio.py` | Motor: analizar, etiquetas, planear serie, guiones, voz en off, crítico, PNG de marca, armar en CapCut |
| `ganchos.py` | La estrategia de ganchos y los que YA ganaron (medidos), en un solo punto: alimenta los prompts, «Sugerir ganchos» y el crítico |
| `resultados.py` | El ciclo de resultados: vistas de cada reel publicado (en `rutas.datos()/resultados.json`) vuelven al sistema |
| `render_mp4.py` | El MP4 terminado desde la línea de tiempo: cuerpo, audio (voz + música + master -14 LUFS) y capas |
| `voz_tts.py` / `entrega_audio.py` | Voz en off con edge-tts (con caché y fail-soft) y pista de voz con duck y master a norma |
| `copys.py` | Caption + primer comentario por reel, con CTA fijo, precios solo del catálogo |
| `gen_music.py` | Música propia sintetizada (numpy, 128 BPM, sin derechos) |
| `productos.json` | 20 productos con precio, descripción, «ideal para» y badge, sacados de la landing |
| `Crear_exe.bat` | Empaqueta con PyInstaller → `dist\ReelStudio\ReelStudio.exe` |
| `requirements.txt` | faster-whisper, pillow, pillow-heif, numpy, pywebview, pymediainfo, imageio |
| `reel_capcut.py` | Versión vieja por línea de comandos |
| `readme-motion/` | Proyecto HyperFrames del video del README |
| `docs/contexto/` | Estos documentos |

`pyCapCut` no está en el repo: se clona aparte en `..\pyCapCut` (`pip install -e ..\pyCapCut`).

## Modelos y herramientas

| Pieza | Qué usa | Para qué |
|---|---|---|
| Visión | `glm-5.3-flash:cloud` o `gemma3:4b` (Ollama) | Describe un fotograma cada 3 s (con la pista del producto y las marcas) |
| Jev | `nimble:latest` vía `/v1/systemone` | Decide usable (sí/no), tipo de toma y cuánto engancha |
| Transcripción | faster-whisper `small` (CPU) | Lo que se dice, para no cortar frases |
| Guion y crítico | `glm-5.3-flash:cloud` (o cualquier modelo de texto) | Escribe cada reel y luego lo revisa como editor |
| CapCut | pyCapCut | Escribe borradores que CapCut abre como propios |
| Medios | ffmpeg / ffprobe | Fotogramas, miniaturas, duración, rotación, copias para el reproductor |

## Datos que se generan en la carpeta de videos

| Archivo | Qué guarda |
|---|---|
| `analisis.json` | Por archivo: duración, lo que se dice (Whisper) y cada toma de 3 s con descripción, tipo, usable, interés y si es «repetida» |
| `etiquetas.json` | Lo que puso el dueño: tipo fijo, producto, nota y marcas `{t, texto}` por archivo |
| `serie.json` | Los reels: formato, título, producto, nombre del borrador, gancho, promesa, clips (con «audio original»), narración y la revisión del crítico |
| `_reel_studio/` | PNG de marca y música por reel, miniaturas y copias de previsualización |
| `_jpg/` | Fotos HEIC convertidas a JPG |

Las etiquetas se aplican **al usar** el análisis (`aplicar_etiquetas`), así que una etiqueta nueva vale sin volver a analizar.

## Formatos de la serie

| Formato | Estructura | Tomas núcleo | Por producto |
|---|---|---|---|
| Unboxing | gancho → sellado → lo abrimos → qué trae → de cerca → precio → CTA | unboxing | Sí |
| Review | gancho → qué es → lo conectamos → cómo suena → detalles → ¿vale la pena? → CTA | prueba de sonido | Sí |
| Educativo | gancho → dato 1 → dato 2 → dato 3 → para quién es → precio → CTA | producto, prueba, unboxing (puede reusar tomas) | Sí |
| Entregas | gancho → sale el pedido → en camino → llegamos → lo prueba → paga después → CTA | entrega en moto, pago | No |
| Así compras | gancho → 5 pasos de compra → CTA | entrega, prueba, pago | No |

**Reparto (`planear_serie`):** cada archivo cuenta como el tipo que más pesa en sus tomas buenas (o el que le puso el dueño) y va a un solo reel, salvo el Educativo, que puede reusar. Un reel necesita al menos **35 s** de tomas buenas; si no, se avisa y no se arma.

## El crítico y la voz en off

**Voz en off (`completar_voz`):**
- Meta: ~2,4 palabras por segundo en cada clip sin «audio original» (lo que lee Nandez).
- Sigue el tiempo real de la voz: si una frase se alarga, el siguiente clip recibe menos; nunca se pasa del final.
- Rellena con frases por paso y con **datos reales del producto** (`productos.json`); el primer clip abre con el gancho dicho.
- Con modelo de texto, solo rellena los huecos que dejó el modelo.

**Crítico (`revisar`):**
1. **Chequeos medibles:** duración (< 20 s descarta, < 25 s grave, > 50 s largo), planos quietos > 5 s, tramos repetidos, producto en pantalla < 10 s, > 40 % fotos, pasos desordenados, cobertura de voz < 70 %, gancho sin voz o de más de 7 palabras.
2. **Editor exigente (modelo de texto):** recibe el guion clip por clip (qué se ve, qué se dice, qué narra la voz), pone nota 0-10, veredicto (publicar / mejorar / descartar) y, si se puede mejorar con el mismo material, devuelve el guion corregido. La corrección solo se aplica si no empeora lo medible.

**Respaldo del modelo (`escribir_guion`):** pide en streaming y prueba de lo más estricto a lo más simple: esquema JSON sin razonamiento → esquema → `json` → texto libre. Corta si pasa de 15 000 caracteres o de 10 minutos.

## La fórmula de los ganchos (29 nov 2026)

Lo que manda lo aprendió de las vistas: reel26 «Preguntó si servían para gaming… y mira su reacción» llego a
1196 orgánicas; lo normal era 100-200. Así que ahora:

- `ganchos.ESTRATEGIA` entra en el prompt del guion y en el crítico: el reel hace sentir el problema o abre una
  historia ANTES de nombrar el producto, y el patrón ganador es «pregunta real de un cliente sin resolver +
  promete su reacción» (bucle que se cierra con la voz real).
- `resultados.json` guarda las vistas por reel (y por gancho de prueba A/B/C/D). Los ganadores suben a los
  prompts como «LO QUE YA GUSTÓ» y encabezan «Sugerir ganchos» en la interfaz.
- El crítico penaliza, además de lo técnico: gancho que abre con el producto, promesa contada incumplida
  («3 cosas» y salen 2), y en «Reacciones reales», gancho sin gente/voz real y bucle sin cerrar (la reacción
  no suena en la segunda mitad).
- En el Guion hay un bloque «Vistas» para anotar cómo le fue a cada reel al día siguiente de publicarlo.

## El ritmo (jump cuts)

`linea_tiempo` admite `cfg["ritmo"]`: cuando un clip tiene habla, una pausa entre frases de más de 0,45 s se
quita (con margen de 0,08 s) y cada corte alterna zoom 1,12× (recortado arriba del centro) para que el salto
se lea como cambio de plano — la receta que se validó a mano en reel14. Subtítulos, narración, chips, CTA y
drop se remapean a los tramos nuevos; se apaga con `"ritmo": false` en `studio_config.json`.

## El ciclo fino de la CLI de HyperFrames (29 nov 2026)

Las escenas animadas ya se renderizaban con `npx hyperframes render` (pin `0.8.77`); ahora usan el ciclo de
edición fino de la CLI, tal como manda su skill:

- **Check antes del render** (`npx hyperframes check --json`): en cada render nuevo de escena corre primero
  lint + errores en runtime + layout + contraste. Hallazgos persistentes → la escena se omite con su motivo en
  el Registro (antes un defecto de texto salía metido en el reel). Si el chequeo no puede correr (sin conexión
  la primera vez, sin navegador), se avisa y se renderiza igual: fail-soft, como todo el sistema.
- **Editor fino en el Guion**: el botón «Editor fino (Studio)» en cada clip de escena ensambla la escena con
  los datos actuales en `%TEMP%\ReelStudio_escenas\` y la abre en el Studio de HyperFrames (`hyperframes
  preview --background`, URL verificada con HTTP 200): timeline vivo para revisar la escena antes de exportar.
- La URL del Studio se ensambla con los datos del guion al pulsar: si editaste los textos, recarga la página
  del Studio y la versión nueva aparece.

## Armado en CapCut (`armar_sel`)

- Pistas: video, textos (gancho y chips), cta, voz (textos para Texto a voz) y música.
- Encuadre: las tomas 4:3 se amplían para llenar el 9:16; si haría falta ampliar más de 1,6× (horizontal), se usa fondo desenfocado. Respeta la rotación del teléfono.
- Volumen: con voz en off, los clips sin «audio original» van en silencio (queda música + voz).
- PNG de marca y música por reel en `_reel_studio/<nombre>/`.
