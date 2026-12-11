"""
Reel Studio · DropAudio CCS
Interfaz para armar reels en CapCut a partir de una carpeta de videos y fotos.

  1. Analizar : Whisper transcribe lo que se dice; un modelo con visión describe un fotograma cada N segundos
                y Jev (nimble) decide si la toma sirve, qué tipo es y qué tan atractiva es.   -> analisis.json
  2. Guion    : un modelo de texto (glm, qwen, deepseek...) arma el reel con el guion "Así compras" (5 pasos),
                sin cortar frases, y escribe la narración.                                     -> seleccion.json
  3. CapCut   : crea el borrador 1080x1920 con clips, textos de marca, música y la narración como textos
                en la pista "voz": en CapCut los seleccionas todos -> Texto a voz -> Nandez.

Instalar (una vez):  pip install faster-whisper pillow pillow-heif numpy
                     pip install -e C:\\Users\\DAN_PC\\Documents\\GitHub\\pyCapCut
Ejecutar:            python reel_studio.py
"""
import rutas
import escenas
import ganchos
import resultados
import json, os, sys, queue, re, subprocess, threading, time, urllib.request, urllib.error, base64, tempfile, io

OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
# AQUI: carpeta de la app (junto al .exe, que Velopack reemplaza en cada update). Los datos del usuario van en rutas.datos().
AQUI = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".avi")
FOTO_EXT = (".jpg", ".jpeg", ".png", ".heic", ".webp")
CAPCUT_DRAFTS = os.path.expandvars(r"%LOCALAPPDATA%\CapCut\User Data\Projects\com.lveditor.draft")
CREAR = 0x08000000 if os.name == "nt" else 0  # sin ventanas de consola para ffmpeg en Windows

TIPOS = {
    "producto_detalle": "Primer plano de audífonos, cables, DAC, intercom o estuche",
    "unboxing": "Abriendo una caja o sacando el producto del empaque",
    "prueba_sonido": "Alguien conectando, probándose o escuchando los audífonos",
    "entrega_moto": "La moto, el trayecto, el baúl o el momento de entregar al cliente",
    "pago": "El cliente pagando con el teléfono o contando dinero",
    "persona": "Una persona hablando a cámara",
    "otro": "Nada de lo anterior o no se distingue",
}
TIPOS_CORTO = {"producto_detalle": "producto de cerca", "unboxing": "unboxing", "prueba_sonido": "prueba de sonido",
               "entrega_moto": "entrega en moto", "pago": "pago", "persona": "persona a cámara", "otro": "otro"}
PASOS = {"1": "Elige tu modelo", "2": "Escríbenos", "3": "Vamos a ti", "4": "Lo pruebas ahí mismo",
         "5": "Y solo entonces, pagas"}
CTA = "Revisas. Escuchas. Luego pagas."

GUION = """Eres editor de reels de DropAudio CCS (audífonos KZ originales en Venezuela; entrega en moto en Caracas,
Guarenas y Guatire; el cliente revisa y prueba ANTES de pagar; 7 días de garantía; precios solo en $).
Arma UN reel vertical de 30 a 45 segundos de formato «{titulo}» con esta estructura:
  {estructura}
Si no hay tomas para un paso, sáltalo. Usa SOLO los archivos del material.
Reglas:
- El gancho es una frase corta (máx. 7 palabras) que detiene el scroll, en la línea de: "{gancho_ej}".
  Si hay una toma de persona hablando a cámara, úsala para el gancho.
- NUNCA cortes una frase: si un clip tiene habla, 'desde' y 'hasta' deben caer fuera de las frases
  (usa los tiempos de 'habla'). Incluye completas las frases útiles.
- Nunca empieces un clip con un saludo, una presentación ni una muletilla («Hola», «buenas», «aquí el chico de
  DropAudio», «bueno», «entonces»): el clip empieza donde empieza la frase útil.
- Clips de 2 a 8 s (hasta 12 s solo si alguien habla). Fotos: 'desde' 0 y 'hasta' 3 a 5. No repitas el mismo tramo.
- El orden debe tener sentido: la caja cerrada va antes que la caja abierta, conectar antes que escuchar, etc.
- El producto tiene que verse de cerca al menos 10 s en total. Ningún plano quieto más de 5 s.
{voz}
- No nombres clientes ni des teléfonos de clientes.
- Prefiere tomas con usable (u) alto e interés (i) alto.
- Productos y precios: usa SOLO los que trae el material («producto: … ($…)»). No inventes modelos ni precios;
  si un archivo no dice producto, no le pongas nombre ni precio. Si vienen «datos del producto», son reales:
  úsalos para la narración y no inventes especificaciones que no estén ahí.
Responde SOLO con JSON:
{{"gancho": "...", "promesa": "frase corta bajo el gancho",
 "clips": [{{"archivo": "...", "desde": 0.0, "hasta": 0.0, "paso": "gancho|1|2|3|4|5|cta", "audio": false, "motivo": "..."}}],
 "narracion": [{{"clip": 0, "en": 0.3, "texto": "..."}}]}}
"""

VOZ_EN_OFF = """- VOZ EN OFF: el reel se cuenta con una voz en off continua (luego se genera en CapCut). Escribe narración para
  CADA clip sin habla importante: unas 2,5 palabras por segundo de clip (un clip de 4 s ≈ 10 palabras), frases que
  se conecten como un solo relato, tono cercano venezolano, que expliquen y vendan sin exagerar.
  En los clips donde alguien dice algo clave (reacción, explicación, cliente) NO narres: marca ese clip con
  "audio": true para dejar su sonido original. 'en' es el segundo dentro del clip donde empieza la frase."""
VOZ_PUNTUAL = """- Narración: frases cortas (máx. 12 palabras), tono cercano venezolano, solo sobre clips SIN habla.
  'en' es el segundo dentro del clip. Marca con "audio": true los clips cuyo sonido original importa."""

# Formatos de la serie. «nucleo»: tipos de toma que definen el formato; «apoyo»: los que lo completan.
# «reglas»: qué tipos buscar en cada paso cuando no hay modelo de texto (o si falla).
FORMATOS = {
    "unboxing": {
        "titulo": "Unboxing", "kicker": "UNBOXING", "por_producto": True, "gancho_ej": "¿Original o réplica? Ábrelo conmigo",
        "gancho_prod": "¿Original o réplica? Se abre aquí",  # sin el nombre: el problema va antes del producto
        "promesa": "Sellado de fábrica ↓",
        "pasos": {"1": "Sellado de fábrica", "2": "Lo abrimos", "3": "Qué trae", "4": "De cerca", "5": "Precio"},
        "estructura": "gancho -> 1 caja sellada -> 2 abriendo -> 3 qué trae (accesorios, cables) -> 4 detalle "
                      "del producto -> 5 precio y garantía -> cta",
        "nucleo": ["unboxing"], "apoyo": ["producto_detalle", "persona"],
        "reglas": [("gancho", ["persona", "unboxing"]), ("1", ["unboxing", "producto_detalle"]), ("2", ["unboxing"]),
                   ("3", ["unboxing", "producto_detalle"]), ("4", ["producto_detalle"]),
                   ("cta", ["producto_detalle", "persona"])]},
    "review": {
        "titulo": "Review", "kicker": "REVIEW", "por_producto": True, "gancho_ej": "¿Unos KZ económicos suenan bien?",
        "gancho_prod": "¿Suenan bien de verdad? Te lo pruebo",
        "promesa": "Te lo pruebo aquí ↓",
        "pasos": {"1": "Qué es", "2": "Lo conectamos", "3": "Cómo suena", "4": "Detalles", "5": "¿Vale la pena?"},
        "estructura": "gancho -> 1 qué es y para quién -> 2 conectarlo -> 3 prueba de sonido y reacción -> "
                      "4 detalles de construcción -> 5 veredicto con precio -> cta",
        "nucleo": ["prueba_sonido"], "apoyo": ["producto_detalle", "persona", "unboxing"],
        "reglas": [("gancho", ["persona", "prueba_sonido"]), ("1", ["producto_detalle", "persona"]),
                   ("2", ["prueba_sonido", "unboxing"]), ("3", ["prueba_sonido"]), ("4", ["producto_detalle"]),
                   ("5", ["persona", "prueba_sonido"]), ("cta", ["producto_detalle", "persona"])]},
    "educativo": {
        "titulo": "Educativo", "kicker": "DATO", "por_producto": True, "reusa": True,
        "gancho_ej": "Lo que nadie te dice de estos KZ", "gancho_prod": "Lo que debes saber del {p} antes de comprarlo",
        "promesa": "Míralo antes de comprar ↓",
        "pasos": {"1": "Dato 1", "2": "Dato 2", "3": "Dato 3", "4": "Para quién es", "5": "Precio"},
        "estructura": "gancho (pregunta o mito) -> 1 primer dato útil -> 2 segundo dato -> 3 tercer dato -> "
                      "4 para quién es -> 5 precio y garantía -> cta. La voz en off explica; las tomas muestran "
                      "el producto de cerca, puesto, conectado. Contenido que enseña, no un unboxing.",
        "nucleo": ["producto_detalle", "prueba_sonido", "unboxing"], "apoyo": ["persona"],
        "reglas": [("gancho", ["persona", "producto_detalle"]), ("1", ["producto_detalle"]), ("2", ["unboxing", "producto_detalle"]),
                   ("3", ["prueba_sonido", "producto_detalle"]), ("4", ["prueba_sonido", "persona"]),
                   ("5", ["producto_detalle"]), ("cta", ["producto_detalle", "persona"])]},
    "entregas": {
        "titulo": "Entregas", "kicker": "ENTREGA", "gancho_ej": "Así llegan tus KZ en Caracas",
        "promesa": "En moto, hasta tu mano ↓",
        "pasos": {"1": "Sale el pedido", "2": "En camino", "3": "Llegamos", "4": "Lo prueba", "5": "Paga después"},
        "estructura": "gancho -> 1 pedido listo -> 2 POV en moto -> 3 llegada -> 4 el cliente prueba -> "
                      "5 paga después de probar -> cta",
        "nucleo": ["entrega_moto", "pago"], "apoyo": ["prueba_sonido", "persona", "producto_detalle"],
        "reglas": [("gancho", ["entrega_moto", "persona"]), ("1", ["producto_detalle", "unboxing"]),
                   ("2", ["entrega_moto"]), ("3", ["entrega_moto"]), ("4", ["prueba_sonido"]), ("5", ["pago"]),
                   ("cta", ["pago", "producto_detalle", "persona"])]},
    "asi_compras": {
        "titulo": "Así compras", "kicker": "PASO", "gancho_ej": "¿Pagas antes y rezas que llegue?",
        "promesa": "Así compras en DropAudio ↓", "pasos": PASOS,
        "estructura": "gancho -> paso 1 Elige tu modelo -> 2 Escríbenos -> 3 Vamos a ti (moto) -> "
                      "4 Lo pruebas ahí mismo -> 5 Y solo entonces, pagas -> cta",
        "nucleo": ["entrega_moto", "prueba_sonido", "pago"], "apoyo": ["producto_detalle", "unboxing", "persona"],
        "reglas": [("gancho", ["persona"]), ("1", ["producto_detalle", "unboxing"]), ("3", ["entrega_moto"]),
                   ("4", ["prueba_sonido", "unboxing"]), ("5", ["pago"]),
                   ("cta", ["producto_detalle", "persona", "otro"])]},
    # El formato del reel que mejor ha funcionado (reel 26): día de entregas con reacciones reales, la voz de
    # verdad manda y el gancho abre un bucle («…y mira su reacción») que se cierra más adelante. Sin tomas de pago.
    "reacciones": {
        "titulo": "Reacciones reales", "kicker": "ENTREGA", "gancho_ej": "Preguntó si servían para gaming…",
        "promesa": "…y mira su reacción ↓",
        "pasos": {"1": "Día de entregas", "2": "Primero lo prueba", "3": "La pregunta de siempre", "4": "Su reacción",
                  "5": "Después paga"},
        "estructura": "gancho (la reacción o la pregunta de un cliente, sin resolver) -> 1 Daniel a cámara: hoy hay "
                      "entregas -> 2 llegada y el cliente lo prueba -> 3 la pregunta que hace el cliente -> "
                      "4 su reacción al escucharlos (aquí se cierra el gancho) -> 5 «primero lo pruebas, después "
                      "pagas» -> cta. Deja el sonido original en todo clip donde alguien habla. NUNCA uses tomas "
                      "de pago, dinero, montos ni teléfonos.",
        "nucleo": ["entrega_moto", "prueba_sonido"], "apoyo": ["persona", "producto_detalle"],
        "ganchos": ["¿Pagarías unos audífonos sin escucharlos primero?",
                    "POV: tus audífonos llegan en moto y los pruebas antes de pagar",
                    "Preguntó si servían para gaming… y mira su reacción",
                    "¿Miedo a que te estafen comprando audífonos online?"],
        "reglas": [("gancho", ["prueba_sonido", "persona"]), ("1", ["persona", "entrega_moto"]),
                   ("2", ["entrega_moto", "prueba_sonido"]), ("3", ["persona", "prueba_sonido"]),
                   ("4", ["prueba_sonido"]), ("5", ["prueba_sonido", "entrega_moto"]),
                   ("cta", ["persona", "producto_detalle", "entrega_moto"])]},
}
ORDEN_FORMATOS = ["unboxing", "review", "educativo", "entregas", "asi_compras", "reacciones"]


# Voz en off de respaldo cuando no hay modelo de texto (el modelo la escribe mucho mejor)
NARR_REGLAS = {
    "unboxing": {"gancho": "¿Original o réplica? Te lo abro aquí mismo.", "1": "Viene sellado de fábrica, como debe ser.",
                 "2": "Lo abrimos con calma para que veas todo.", "3": "Esto es lo que trae la caja.",
                 "4": "Fíjate en el acabado de cerca.", "5": "{p}, a {pr}, con siete días de garantía.",
                 "cta": "Comenta asesoría y te ayudamos a elegir."},
    "review": {"gancho": "¿Vale la pena? Te lo pruebo.", "1": "Este es el {p}.", "2": "Lo conectamos y vamos a escucharlo.",
               "3": "Escucha cómo suena.", "4": "Mira los detalles de construcción.", "5": "Por {pr}, para mí sí vale la pena.",
               "cta": "Comenta asesoría y te ayudamos a elegir."},
    "educativo": {"gancho": "Antes de comprarlo, mira esto.", "1": "{ord}: así se ve de cerca el {p}.",
                  "2": "{ord}: esto es lo que trae la caja.", "3": "{ord}: así suena puesto.",
                  "4": "Es para ti si quieres mejor sonido sin gastar de más.", "5": "Cuesta {pr} y tiene siete días de garantía.",
                  "cta": "Comenta asesoría y te ayudamos a elegir."},
    "entregas": {"gancho": "Así llegan tus KZ.", "1": "Tu pedido sale listo y sellado.", "2": "Vamos en moto hasta tu mano.",
                 "3": "Llegamos.", "4": "Lo conectas y lo pruebas ahí mismo.", "5": "Y solo si te gusta, pagas.",
                 "cta": "Comenta asesoría."},
    "asi_compras": {"gancho": "¿Pagas antes y rezas que llegue?", "1": "Paso uno: eliges tu modelo.",
                    "2": "Paso dos: nos escribes.", "3": "Paso tres: vamos a ti, en moto.",
                    "4": "Paso cuatro: lo pruebas ahí mismo.", "5": "Y solo entonces, pagas.", "cta": "Comenta asesoría."},
    "reacciones": {"gancho": "Mira su reacción.", "1": "Hoy fue día de entregas en moto.", "2": "Llegamos y lo prueba ahí mismo.",
                   "3": "Esta es la pregunta que más nos hacen.", "4": "Y esta fue su reacción.",
                   "5": "Primero lo pruebas. Después pagas.", "cta": "Comenta asesoría."},
}


def nombre_corto(p):
    """«KZ AE01 (Adaptador BT)» -> «KZ AE01» para ganchos y textos en pantalla."""
    return re.sub(r"\s*\([^)]*\)", "", p or "").strip() or p


def ordinal_es(n):
    """«Primero», «Segundo»… para la voz en off, derivada del número de pasos vistos: así la voz dice siempre
    lo mismo que el chip «Dato N» en pantalla (el chip de armar_sel numera igual)."""
    if 1 <= n <= 7:
        return ("Primero", "Segundo", "Tercero", "Cuarto", "Quinto", "Sexto", "Séptimo")[n - 1]
    return f"Dato {n}"


def _orden_pasos(sel, formato):
    """{paso: número} con el número que verá el chip «Dato N»: cada paso del formato, la primera vez que
    aparece, en el orden del reel (las escenas también consumen paso, como en armar_sel)."""
    pasos_fmt = FORMATOS.get(formato, FORMATOS["asi_compras"])["pasos"]
    orden, n = {}, 0
    for c in sel.get("clips", []):
        p = str(c.get("paso", ""))
        if p in pasos_fmt and p not in orden:
            n += 1
            orden[p] = n
    return orden


def _texto_narracion(plantilla, paso, orden, producto, pr):
    """Una frase de NARR_REGLAS con el nombre corto del producto y el precio («13 dólares»/«buen precio»);
    los ordinales («{ord}») salen de la posición del paso entre los vistos."""
    texto = plantilla[paso]
    val = {"p": nombre_corto(producto) or "este modelo",
           "pr": f"{pr:g} dólares" if isinstance(pr, (int, float)) else "buen precio"}
    if "{ord}" in texto:
        val["ord"] = ordinal_es(orden.get(paso, 1))
    return texto.format(**val)


def narracion_de_plantilla(sel, formato, producto=None, catalogo=None):
    """La voz en off de respaldo para un guion sin modelo (o con el modelo fallido): una frase por cada clip
    con paso en la plantilla. Donde habla alguien de verdad no va nada, y los ordinales («Primero:»,
    «Segundo:») salen de la posición del paso entre los vistos, para que nunca contradigan al chip «Dato N»."""
    plantilla = NARR_REGLAS.get(formato, {})
    if not plantilla:
        return []
    pr = precio_de(producto, catalogo) if producto else None
    orden = _orden_pasos(sel, formato)
    return [{"clip": i, "en": 0.3, "texto": _texto_narracion(plantilla, str(c.get("paso", "")), orden, producto, pr)}
            for i, c in enumerate(sel.get("clips", []))
            if str(c.get("paso", "")) in plantilla and not es_escena(c) and not tiene_habla(c)]


def completar_voz(sel, formato, producto, precio=None, info=None):
    """Rellena SOLO los huecos de voz en off (clips sin habla real y sin voz ya escrita): lo que ya hay no lo
    toca y donde habla alguien no mete voz de plantilla. La llaman el botón «Completar la voz en off» de la
    interfaz web y el crítico. `info` (los datos de la tienda) queda disponible para enriquecer la frase.
    Devuelve el número de frases añadidas."""
    plantilla = NARR_REGLAS.get(formato, {})
    if not plantilla:
        return 0
    narr = list(sel.get("narracion") or [])
    cubiertos = set()
    for n in narr:
        try:
            cubiertos.add(int(n["clip"]))
        except (KeyError, TypeError, ValueError):
            continue
    orden = _orden_pasos(sel, formato)
    nuevas = []
    for i, c in enumerate(sel.get("clips", [])):
        p = str(c.get("paso", ""))
        if es_escena(c) or i in cubiertos or tiene_habla(c) or p not in plantilla:
            continue
        nuevas.append({"clip": i, "en": 0.3, "texto": _texto_narracion(plantilla, p, orden, producto, precio)})
    sel["narracion"] = narr + nuevas
    return len(nuevas)


# ---------------------------------------------------------------- Ollama
class ErrorOllama(urllib.error.HTTPError):
    """El fallo de Ollama con su motivo real (el «error» del JSON de respuesta) y no solo «HTTP Error 400».
    Sigue siendo un HTTPError: el que ya lo atrapaba por el código sigue atrapándolo."""
    detalle = ""

    def __str__(self):
        return f"HTTP Error {self.code}: {self.reason}" + (f" · {self.detalle}" if self.detalle else "")


def detalle_http(e):
    """El texto de «error» que manda Ollama en el cuerpo de una respuesta fallida (o el cuerpo tal cual)."""
    try:
        raw = e.read().decode(errors="ignore")
    except Exception:
        raw = ""
    try:
        return str(json.loads(raw).get("error") or "").strip() or raw.strip()
    except ValueError:
        return raw.strip()


def motivo_ollama(e, modelo=None):
    """De un fallo al hablar con Ollama a una frase que dice qué pasó y cómo se arregla."""
    m = f" «{modelo}»" if modelo else ""
    if isinstance(e, urllib.error.HTTPError):
        d = (getattr(e, "detalle", "") or detalle_http(e)).strip()
        b = d.lower()
        if "no longer supported" in b:
            return (f"el modelo{m} quedó en un formato viejo tras actualizar Ollama y ya no responde. "
                    f"Descárgalo de nuevo en Configuración → Modelos (o ejecuta `ollama pull {modelo}`)")
        if "not found" in b or "does not exist" in b:
            return f"el modelo{m} no está descargado en Ollama (descárgalo en Configuración → Modelos)"
        if "decision model" in b:
            return f"el modelo{m} no es un modelo de decisiones (sirve uno tipo «nimble»)"
        return f"Ollama respondió {e.code}: {d[:240] or e.reason}"
    if isinstance(e, urllib.error.URLError):
        r = getattr(e, "reason", e)
        return (f"Ollama no respondió a tiempo ({getattr(e, 'reason', '')})" if isinstance(r, TimeoutError)
                else f"no se pudo conectar con Ollama en {OLLAMA} (¿está abierto?)")
    return str(e) or repr(e)


def ollama(path, body=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OLLAMA + path, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:  # el código solo decía «HTTP Error 400»; el motivo iba en el cuerpo
        raw = e.read()
        try:
            det = str(json.loads(raw).get("error") or "").strip() or raw.decode(errors="ignore").strip()
        except ValueError:
            det = raw.decode(errors="ignore").strip()
        err = ErrorOllama(e.url, e.code, e.reason, e.headers, io.BytesIO(raw))
        err.detalle = det
        raise err from e


def modelos():
    """[(nombre, ve_imagenes)]"""
    out = []
    for m in ollama("/api/tags")["models"]:
        try:
            caps = ollama("/api/show", {"model": m["name"]}).get("capabilities", [])
        except Exception:
            caps = []
        out.append((m["name"], "vision" in caps))
    return out


def describir(img, modelo, pista=""):
    with open(img, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    # Sin contexto de tienda ni de moto: lo sugestionaba («repartidor en moto entregando» para Daniel hablando a
    # cámara) y la pregunta por la borrosidad hacía que casi toda toma buena se describiera «un poco borrosa u
    # oscura», con lo que el modelo de decisiones la descartaba. La calidad de la imagen se mide (calidad_fotograma).
    p = ("Describe en 2 frases, en español, qué se ve en este fotograma de un video grabado con un teléfono. "
         "Di quién aparece y qué está haciendo (por ejemplo: mira y habla a la cámara; se pone audífonos o se los "
         "enseña a alguien; muestra un audífono, su caja o un cable de cerca; abre una caja; entrega o recibe un "
         "pedido; va sobre una moto). Di qué se ve de cerca y qué de lejos. No inventes marcas ni nombres de negocios."
         + (f" Dato del dueño: {pista}." if pista else ""))
    return ollama("/api/generate", {"model": modelo, "prompt": p, "images": [b64], "stream": False})["response"].strip()


def decidir(desc, habla, modelo):
    q = {
        "usable": {"type": "noul", "instructions": "¿La toma se ve nítida, con buena luz y estable, apta para un reel?"},
        "tipo": {"type": "choice", "instructions": "¿Qué tipo de toma es?", "criteria": TIPOS},
        "interes": {"type": "score", "instructions": "¿Qué tan atractiva es para detener el scroll en Instagram?",
                    "criteria": ["Relleno", "Normal", "Muy atractiva"]},
    }
    a = ollama("/v1/systemone", {"model": modelo, "state": {"toma": desc, "se_dice": habla or "(nada)"},
                                 "questions": q})["answers"]
    return {"usable": round(a["usable"]["noul"], 3), "tipo": a["tipo"]["choice"],
            "interes": round(a["interes"]["score"] / 2, 3)}  # score viene en índice 0..2


def escribir_guion(material, modelo, log=lambda *a: None, limite=600, formato="asi_compras", voz=True, sistema=None,
                   esquema=None):
    """Pide el guion en streaming: se ve el avance (pensando / escribiendo) y nunca se queda colgado sin aviso.
    Desactiva el «razonamiento» largo de los modelos que piensan (think: false) si el modelo lo admite.
    Si Ollama rechaza el esquema (p. ej. un servidor viejo sin «anyOf»), reintenta con "format": "json"
    y el prompt describe la forma; validar() descarta lo que no sirva."""
    body = {"model": modelo, "stream": True, "format": esquema or ESQUEMA_GUION_VIDEO, "think": False,
            "options": {"num_ctx": 16384, "num_predict": 3000, "temperature": 0.5},
            "messages": [{"role": "system", "content": sistema or prompt_formato(formato, voz)},
                         {"role": "user", "content": material}]}
    inicio, ultimo, txt, pensado = time.time(), 0, [], 0
    for intento in (1, 2, 3):
        try:
            req = urllib.request.Request(OLLAMA + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:  # 180 s sin recibir nada = colgado
                for linea in r:
                    if not linea.strip():
                        continue
                    trozo = json.loads(linea)
                    if trozo.get("error"):
                        raise RuntimeError(trozo["error"])
                    msg = trozo.get("message", {})
                    pensado += len(msg.get("thinking") or "")
                    txt.append(msg.get("content") or "")
                    ahora = time.time()
                    if ahora - inicio > limite:
                        raise TimeoutError(f"{modelo} tardó más de {limite // 60} min")
                    if sum(map(len, txt)) > 15000:  # un guion real ocupa 2-5 mil caracteres: se quedó en bucle
                        raise RuntimeError("la respuesta se desbocó (más de 15 000 caracteres)")
                    if ahora - ultimo > 1:
                        ultimo, n = ahora, sum(map(len, txt))
                        seg = int(ahora - inicio)
                        log("estado", f"{modelo} escribiendo el guion… {n} caracteres · {seg} s" if n else
                                      f"{modelo} pensando… {pensado} caracteres · {seg} s")
                    if trozo.get("done"):
                        break
            break
        except urllib.error.HTTPError as e:
            detalle = e.read().decode(errors="ignore")
            if intento < 3 and "think" in body and "think" in detalle.lower():  # no acepta think:false
                body.pop("think"); txt.clear(); continue
            if intento < 3 and isinstance(body["format"], dict) and re.search(r"schema|format|grammar|anyof",
                                                                             detalle, re.I):
                body["format"] = "json"; txt.clear(); continue  # esquema no admitido: JSON libre
            raise RuntimeError(f"Ollama respondió {e.code}: {detalle[:200]}")
    return leer_json("".join(txt))


def leer_json(txt):
    """JSON del modelo, tolerando texto alrededor y comas sobrantes."""
    txt = txt[txt.find("{"): txt.rfind("}") + 1]
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", txt))


# Esquema que Ollama impone a la salida: evita JSON roto y respuestas que no terminan
_PASOS_ENUM = ["gancho", "1", "2", "3", "4", "5", "cta"]
_CLIP_VIDEO = {
    "type": "object", "required": ["archivo", "desde", "hasta", "paso"],
    "properties": {"archivo": {"type": "string"}, "desde": {"type": "number"}, "hasta": {"type": "number"},
                   "paso": {"type": "string", "enum": _PASOS_ENUM},
                   "audio": {"type": "boolean"},
                   "motivo": {"type": "string"}}}
try:
    _TIPOS_ESCENA = sorted(escenas.catalogo())
except (OSError, ValueError):  # sin catalogo.json (instalación rota): el esquema sigue siendo válido
    _TIPOS_ESCENA = ["comparativa", "cta", "para_quien", "precio", "tres_datos"]
# Una escena: el modelo solo elige la plantilla y escribe sus textos. «datos» queda abierto (cada tipo tiene sus
# variables); lo valida escenas.validar_escena dentro de validar().
_CLIP_ESCENA = {
    "type": "object", "required": ["escena", "paso", "datos"],
    "properties": {"escena": {"type": "string", "enum": _TIPOS_ESCENA},
                   "paso": {"type": "string", "enum": _PASOS_ENUM},
                   "datos": {"type": "object"}}}


def _esquema_guion(clip):
    return {
        "type": "object", "required": ["gancho", "promesa", "clips", "narracion"],
        "properties": {
            "gancho": {"type": "string"}, "promesa": {"type": "string"},
            "clips": {"type": "array", "maxItems": 14, "items": clip},
            "narracion": {"type": "array", "maxItems": 20, "items": {
                "type": "object", "required": ["clip", "en", "texto"],
                "properties": {"clip": {"type": "integer"}, "en": {"type": "number"}, "texto": {"type": "string"}}}}}}


ESQUEMA_GUION = _esquema_guion({"anyOf": [_CLIP_VIDEO, _CLIP_ESCENA]})  # video o escena animada
ESQUEMA_GUION_VIDEO = _esquema_guion(_CLIP_VIDEO)  # reels sin escenas: igual que siempre


# ---------------------------------------------------------------- medios
def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, creationflags=CREAR, **kw)


def duracion(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], text=True)
    return float(out.stdout.strip())


def fotograma(path, t, destino):
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
         "-vf", "scale=640:-2", destino], check=True)
    return destino


def foto_compatible(path):
    """HEIC -> JPG (CapCut y el modelo de visión no siempre leen HEIC)."""
    if not path.lower().endswith(".heic"):
        return path
    from PIL import Image
    import pillow_heif
    pillow_heif.register_heif_opener()
    dest = os.path.join(os.path.dirname(path), "_jpg", os.path.splitext(os.path.basename(path))[0] + ".jpg")
    if not os.path.exists(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        Image.open(path).convert("RGB").save(dest, quality=92)
    return dest


_whisper = {}
_SIN_CUDA = []


def _audio(path, ini=None, dur=None):
    """El audio de un archivo (o de un tramo que empieza en `ini` y dura `dur`) como números: mono, 16 kHz."""
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"]
    if ini is not None:
        cmd += ["-ss", f"{max(0.0, ini):.3f}", "-t", f"{dur:.3f}"]
    raw = run(cmd + ["-i", path, "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def _pasar_whisper(x, tam, pista, vad):
    """Whisper con tiempos por palabra -> lista de segmentos. En la tarjeta gráfica si la hay (varias veces más
    rápido, y así el modelo «medium» no cuesta nada); si no hay o falla, en el procesador."""
    for clave, kwargs in ((("cuda", tam), dict(device="cuda", compute_type="float16")),
                          (("cpu", tam), dict(device="cpu", compute_type="int8"))):
        if clave[0] == "cuda" and _SIN_CUDA:
            continue
        try:
            if clave not in _whisper:
                from faster_whisper import WhisperModel
                _whisper[clave] = WhisperModel(tam, **kwargs)
            segs, _ = _whisper[clave].transcribe(x, language="es", word_timestamps=True, vad_filter=vad,
                                                 initial_prompt=pista or None)
            return list(segs)  # se recorre aquí dentro: sin memoria en la tarjeta, el fallo aparece al leer
        except Exception:
            _whisper.pop(clave, None)
            if clave[0] == "cuda":
                _SIN_CUDA.append(True)  # no hay CUDA o se quedó sin memoria: en esta sesión ya no se intenta
    raise RuntimeError("Whisper no pudo transcribir el audio")


def _palabras_de(segs, base=0.0):
    """Cada palabra con su tiempo (a partir de `base`)."""
    palabras = []
    for s in segs:
        for k, w in enumerate(s.words or []):
            t = w.word
            if not t.strip():
                continue
            # un trozo sin espacio delante es la continuación de la palabra anterior («cas» + «tor»); la
            # puntuación se pega a la palabra que cierra
            if k == 0 or (t.startswith(" ") and re.search(r"\w", t.strip())):
                palabras.append({"ini": round(base + w.start, 2), "fin": round(base + w.end, 2), "texto": t.strip()})
            else:
                palabras[-1]["fin"] = round(base + w.end, 2)
                palabras[-1]["texto"] += t if re.search(r"\w", t.strip()) else t.strip()
    return palabras


def transcribir(path, tam, pista=""):
    """-> {"habla": frases con sus tiempos, "palabras": cada palabra con los suyos}.
    Se piden los tiempos por palabra y las frases se arman cortando donde el hablante cierra (punto, signos de
    interrogación o exclamación, o una pausa real): Whisper agrupa varias frases en un segmento largo y un clip
    pedido en segundos justos caía en mitad de ese segmento, es decir, en mitad de una frase."""
    if tam == "(ninguno)":
        return {"habla": [], "palabras": []}
    x = _audio(path)
    if len(x) < 16000:
        return {"habla": [], "palabras": []}
    palabras = _palabras_de(_pasar_whisper(x, tam, pista, vad=True))
    return {"habla": [f for f in frases_de_palabras(palabras) if not _ALUCINACION.search(f["texto"])], "palabras": palabras}


def actualizar_habla(datos, cfg, carpeta, archivos, log, salida):
    """Cambió el modelo de Whisper en la configuración (o el análisis es anterior a los tiempos por palabra): lo ya
    analizado se vuelve a transcribir, solo el habla, sin repetir la visión ni las decisiones. Los subtítulos y los
    cortes de los clips salen de esa transcripción."""
    viejos = [n for n in archivos if n in datos and not datos[n].get("foto")
              and (datos[n].get("modelos") or {}).get("whisper") != cfg["whisper"]]
    for k, nombre in enumerate(viejos):
        log("estado", f"Cambió el modelo de transcripción («{cfg['whisper']}»): se vuelve a transcribir {nombre} "
                      f"({k + 1}/{len(viejos)})")
        try:
            t = transcribir(os.path.join(carpeta, nombre), cfg["whisper"], pista_whisper(cfg.get("catalogo")))
            datos[nombre].update(habla=t["habla"], palabras=t["palabras"])
            datos[nombre].setdefault("modelos", {})["whisper"] = cfg["whisper"]
            tmpjson = salida + ".tmp"
            json.dump(datos, open(tmpjson, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            os.replace(tmpjson, salida)
        except Exception as e:
            log("error", f"{nombre}: no se pudo volver a transcribir ({e})")
        log("progreso", (k + 1, len(viejos)))


# Frases que Whisper inventa sobre un silencio o una música; si se quedan, acaban en los subtítulos
_ALUCINACION = re.compile(r"amara\.org|subt[ií]tulos (por|realizados|hechos|realizadas) (por )?(la comunidad)|"
                           r"^[\s¡!.,]*(suscr[ií]bete|gracias por ver)[\s¡!.,]*$|suscr[ií]banse", re.I)


_FIN_FRASE = re.compile(r"[.!?…]+[\"'»)]*$")

# Lo que Whisper oye mal en este negocio y lo que la persona dijo en realidad. Se corrige en los subtítulos y en
# lo que lee el modelo que escribe el guion (en el lote del 4/12/2026 «Castor» salía «casetas» o «casetes»).
CORRECCIONES = {"casetas": "Castor", "casetes": "Castor", "casete": "Castor", "casetas pro bass": "Castor Pro Bass",
                "casete pro bass": "Castor Pro Bass", "probuzz": "Pro Bass", "pro buzz": "Pro Bass",
                "audífones": "audífonos", "audífona": "audífono", "audiofono": "audífono", "audiofonos": "audífonos",
                "proharm": "Pro Harman", "hightech de audio": "jack de audio",
                "chiquitrop audio": "DropAudio", "chiquetrop audio": "DropAudio", "chicotrop audio": "DropAudio",
                "chiquitrop": "DropAudio", "chiquetrop": "DropAudio", "drop audio": "DropAudio"}
_CORREGIR = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(CORRECCIONES, key=len, reverse=True)) + r")\b", re.I)


def corregir(texto):
    texto = _CORREGIR.sub(lambda m: CORRECCIONES[m.group(0).lower()], texto or "")
    # Una grosería suelta no se escribe en el subtítulo (el audio se oye igual): en un reel de la tienda sobra
    texto = _GROSERIA.sub(" ", texto)
    return re.sub(r"\s+([,.!?;])", r"\1", " ".join(texto.split())).strip()


_GROSERIA = re.compile(r"\b(?:coño|coñazo|verga|puñeta|puneta|puta|mierda|joder|maric[óo]n\w*)\b[,.!?;]*", re.I)


def frases_de_palabras(palabras, pausa=0.35, pausa_coma=0.22, minimo=0.3):
    """Palabras -> frases. Se corta donde el hablante cierra: punto o signos, una pausa de `pausa` segundos, o una
    coma seguida de `pausa_coma`. Las frases de menos de `minimo` s se pegan a la anterior si no hay pausa."""
    frases, act = [], []
    for i, p in enumerate(palabras):
        act.append(p)
        if i < len(palabras) - 1:
            hueco = palabras[i + 1]["ini"] - p["fin"]
            ultima = palabras[i + 1]
            cerrar = (_FIN_FRASE.search(p["texto"]) or hueco >= pausa
                      or (p["texto"].endswith((",", ";", ":")) and hueco >= pausa_coma))
        else:
            cerrar = True
        if cerrar:
            frases.append({"ini": act[0]["ini"], "fin": act[-1]["fin"], "texto": corregir(" ".join(x["texto"] for x in act))})
            act = []
    out = []
    for f in frases:
        if out and f["fin"] - f["ini"] < minimo and f["ini"] - out[-1]["fin"] < pausa:
            out[-1] = {"ini": out[-1]["ini"], "fin": f["fin"], "texto": out[-1]["texto"] + " " + f["texto"]}
        else:
            out.append(f)
    return out


def pista_whisper(catalogo):
    """Lo que Whisper suele escribir mal (la tienda y los modelos del catálogo) se le da antes de transcribir.
    Corto: un aviso largo hace que Whisper repita texto."""
    nombres = []
    for p in catalogo or []:
        n = nombre_corto(p.get("nombre", "")).strip()
        n = re.sub(r"^KZ\s+", "", n, flags=re.I).strip()
        if n and n.lower() not in [x.lower() for x in nombres]:
            nombres.append(n)
    if not nombres:
        return ""
    return "Audífonos KZ de DropAudio CCS en Venezuela: " + ", ".join(nombres[:16]) + "."


# ---------------------------------------------------------------- 1. analizar
def huella(img):
    """Miniatura gris 24x24 para comparar fotogramas sin llamar a ningún modelo."""
    from PIL import Image
    with Image.open(img) as im:
        return list(im.convert("L").resize((24, 24)).getdata())


def calidad_fotograma(img):
    """Luz y nitidez MEDIDAS en el fotograma, no la opinión de un modelo sobre una descripción: la descripción
    decía «un poco borrosa y oscura» en tomas nítidas a pleno sol y el veredicto heredaba esa frase."""
    import numpy as np
    from PIL import Image
    with Image.open(img) as im:
        g = np.asarray(im.convert("L"), dtype=np.float32)
    if g.size < 16:
        return {"luz": 128.0, "oscura": 0.0, "quemada": 0.0, "nitidez": 0.0}
    k = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return {"luz": round(float(g.mean()), 1), "oscura": round(float((g < 24).mean()), 3),
            "quemada": round(float((g > 240).mean()), 3), "nitidez": round(float(k.var()), 1)}


def tipo_de_apoyo(descripcion, tipo):
    """Si el modelo de decisiones no supo clasificar («otro»), decide lo que nombra la descripción. Sin contexto,
    las tomas de la moto y del trayecto (el corazón de las entregas) salían como «otro» y el formato de reacciones
    se quedaba sin material. Solo ese caso: lo demás lo decide el modelo."""
    return "entrega_moto" if tipo == "otro" and _EN_MOTO.search(descripcion or "") else tipo


_EN_MOTO = re.compile(r"\bmotos?\b|motocicletas?|casco de moto|manubrio|retrovisor|ba[úu]l|repartidor|entrega\w*|"
                      r"paquetes?|pedido", re.I)


def usable_medida(veredicto, medida, referencia):
    """El «usable» del modelo, corregido con lo que se mide. `referencia` = la nitidez del 10 % de las tomas más
    nítidas del MISMO archivo (cada cámara da una escala distinta). Quemada o muy oscura se queda descartada;
    si el modelo la descartó pero el fotograma está bien expuesto y no es de las borrosas del archivo, se salva
    (la descripción dijo «borrosa» y no lo era)."""
    if medida["luz"] > 240 or medida["quemada"] > 0.4:
        return min(veredicto, 0.1)
    if medida["luz"] < 30 or medida["oscura"] > 0.6:
        return min(veredicto, 0.25)
    if veredicto < 0.5 and referencia and medida["nitidez"] >= 0.05 * referencia:
        return 0.6
    return veredicto


def parecidos(a, b, umbral):
    return a is not None and b is not None and sum(abs(x - y) for x, y in zip(a, b)) / len(a) < umbral


# ---------------------------------------------------------------- etiquetas del dueño
def leer_etiquetas(carpeta):
    """etiquetas.json: {archivo: {"tipo": "...", "producto": "...", "nota": "..."}} puesto a mano antes o después
    de analizar. El tipo manda sobre lo que decida Jev y el producto evita mezclar modelos y precios."""
    p = os.path.join(carpeta, "etiquetas.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def guardar_etiquetas(carpeta, etiq):
    etiq = {k: {c: v for c, v in e.items() if v not in ("", None, [])} for k, e in etiq.items()}
    etiq = {k: e for k, e in etiq.items() if e}
    tmp = os.path.join(carpeta, "etiquetas.json.tmp")
    json.dump(etiq, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(carpeta, "etiquetas.json"))
    return etiq


def precio_de(producto, catalogo):
    for p in catalogo or []:
        if p.get("nombre", "").strip().lower() == (producto or "").strip().lower():
            return p.get("precio")
    return None


def pista_de(e, catalogo):
    """Texto corto para la visión y el guion: «KZ Castor ($25) · entrega en moto · nota»."""
    if not e:
        return ""
    partes = []
    if e.get("producto"):
        pr = precio_de(e["producto"], catalogo)
        partes.append(f"el producto es {e['producto']}" + (f" (${pr:g})" if isinstance(pr, (int, float)) else ""))
    if e.get("tipo"):
        partes.append(f"es una toma de {TIPOS_CORTO.get(e['tipo'], e['tipo'])}")
    if e.get("nota"):
        partes.append(e["nota"])
    return "; ".join(partes)


def aplicar_etiquetas(datos, etiq, catalogo=None):
    """Copia del análisis con lo que dijo el dueño: tipo fijo en todas las tomas y producto/precio por archivo.
    Se aplica al usarlo, así una etiqueta puesta después del análisis también vale sin reanalizar."""
    out = {}
    for k, d in datos.items():
        e = etiq.get(k) or {}
        if not e:
            out[k] = d; continue
        d = dict(d)
        if e.get("tipo") in TIPOS:
            d["tomas"] = [dict(t, tipo=e["tipo"], tipo_fijo=True) for t in d["tomas"]]
        if e.get("producto"):
            d["producto"] = e["producto"].strip()
            d["precio"] = precio_de(d["producto"], catalogo)
        if e.get("nota"):
            d["nota"] = e["nota"]
        if e.get("marcas"):
            d["marcas"] = e["marcas"]
        out[k] = d
    return out


def comprobar_modelos(cfg):
    """Antes de gastar minutos en el lote: una llamada mínima a la visión y al modelo que decide. Si una no
    responde, se explica aquí qué pasó y cómo se arregla, en vez de fallar archivo por archivo (un lote de
    26 archivos tarda 7 minutos en fallar). Lanza RuntimeError con el motivo; lo ya analizado se conserva."""
    import shutil
    try:
        ollama("/v1/systemone", {"model": cfg["jev"], "state": {"toma": "una persona habla a cámara", "se_dice": "(nada)"},
                                 "questions": {"usable": {"type": "noul", "instructions": "¿La toma sirve?"}}}, timeout=120)
    except Exception as e:
        raise RuntimeError(f"El modelo que decide si una toma sirve ({cfg['jev']}) no responde: "
                           f"{motivo_ollama(e, cfg['jev'])}.") from e
    tmp = tempfile.mkdtemp(prefix="reel_studio_")
    try:
        from PIL import Image
        img = os.path.join(tmp, "sonda.jpg")
        Image.new("RGB", (64, 64), (128, 128, 128)).save(img, quality=70)
        try:
            describir(img, cfg["vision"])
        except Exception as e:
            raise RuntimeError(f"El modelo de visión ({cfg['vision']}) no responde: "
                               f"{motivo_ollama(e, cfg['vision'])}.") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def analizar(carpeta, cfg, log, rehacer=False):
    """Analiza en paralelo: varios archivos a la vez, Whisper en su propio turno y un solo ffmpeg por video.
    Con «saltar_repetidos», un fotograma casi igual al anterior reutiliza la descripción en vez de llamar a la visión."""
    import shutil
    from concurrent.futures import ThreadPoolExecutor, as_completed
    salida = os.path.join(carpeta, "analisis.json")
    datos = {} if rehacer or not os.path.exists(salida) else json.load(open(salida, encoding="utf-8"))
    archivos = sorted(f for f in os.listdir(carpeta) if f.lower().endswith(VIDEO_EXT + FOTO_EXT))
    for nombre in archivos:
        if nombre in datos:
            log("fila", datos[nombre])
    pendientes = [f for f in archivos if f not in datos]
    n = max(1, int(cfg.get("simultaneos", 6)))
    saltar = bool(cfg.get("saltar_repetidos", True))
    umbral = float(cfg.get("umbral_repetido", 5))  # diferencia media de gris (0-255): quieto ≈ 1-4, con movimiento > 10
    guardar_lock, whisper_lock = threading.Lock(), threading.Lock()
    hechos, ahorradas = [0], [0]
    log("progreso", (0, len(pendientes)))
    if not rehacer:  # con otro modelo de transcripción, lo ya analizado no se queda con el habla vieja
        actualizar_habla(datos, cfg, carpeta, archivos, log, salida)
    if not pendientes:
        return datos
    comprobar_modelos(cfg)  # si un modelo no responde, mejor saberlo aquí que archivo por archivo
    log("estado", f"Analizando {len(pendientes)} archivos nuevos, {n} a la vez"
                  + (f" ({len(archivos) - len(pendientes)} ya estaban)" if len(pendientes) < len(archivos) else ""))
    llamadas = ThreadPoolExecutor(n)  # tope de llamadas simultáneas a Ollama (visión + Jev)
    etiq, catalogo = leer_etiquetas(carpeta), cfg.get("catalogo", [])

    def juzgar(desc, dicho, tipo_fijo):
        dec = decidir(desc, dicho, cfg["jev"])
        return dict(dec, tipo=tipo_fijo) if tipo_fijo else dec

    def uno(nombre):
        path = os.path.join(carpeta, nombre)
        e = etiq.get(nombre) or {}
        pista, tipo_fijo = pista_de(e, catalogo), (e.get("tipo") if e.get("tipo") in TIPOS else None)
        tmp = tempfile.mkdtemp(prefix="reel_studio_")
        try:
            if nombre.lower().endswith(FOTO_EXT):
                foto, dur, habla, palabras, ventanas = True, 4.0, [], [], [(0.0, 4.0)]
                imgs = [foto_compatible(path)]
            else:
                foto, dur = False, duracion(path)
                with whisper_lock:  # un solo Whisper a la vez (CPU); mientras, los demás siguen con la visión
                    transcrito = transcribir(path, cfg["whisper"], pista_whisper(cfg.get("catalogo")))
                habla, palabras = transcrito["habla"], transcrito["palabras"]
                ventanas = [(round(t, 2), round(min(cfg["paso"], dur - t), 2))
                            for t in frange(0, dur, cfg["paso"]) if dur - t >= 1.0]
                imgs = [fotograma(path, ini + d / 2, os.path.join(tmp, f"f_{k:04d}.jpg")) for k, (ini, d) in enumerate(ventanas)]
            # decidir qué fotogramas necesitan la visión y cuáles repiten al anterior
            plan, ultima_huella, ref = [], None, None
            for k, ((ini, d), img) in enumerate(zip(ventanas, imgs)):
                dicho = " ".join(h["texto"] for h in habla if h["fin"] > ini and h["ini"] < ini + d)
                h = huella(img) if saltar else None
                repetido = saltar and ref is not None and parecidos(h, ultima_huella, umbral)
                if not repetido:
                    ref, ultima_huella = k, h
                plan.append((ini, d, img, dicho, ref if repetido else None))
            # primero las tomas nuevas (en paralelo), luego las repetidas copian la descripción
            def pista_v(ini, d):  # nota general + marcas del dueño que caen en esta ventana
                ms = [m["texto"] for m in e.get("marcas", []) if ini - 1 <= m["t"] <= ini + d + 1]
                return "; ".join([x for x in [pista] + ms if x])
            # Dos fases por archivo: la visión de todas las tomas nuevas y LUEGO las decisiones de todas. Si se
            # alterna visión y decisiones toma a toma, Ollama descarga y recarga un modelo u otro en cada cambio
            # (~5 s cada vez con gemma3:4b y nimble en una GPU de 8 GB) y el lote tarda horas en vez de minutos.
            futuros = {k: llamadas.submit(describir, img, cfg["vision"], pista_v(ini, d))
                      for k, (ini, d, img, dicho, rep) in enumerate(plan) if rep is None}
            descs = {k: f.result() for k, f in futuros.items()}
            for k, (ini, d, img, dicho, rep) in enumerate(plan):
                if rep is not None:  # la repetida copia la descripción de la toma con la que coincide
                    descs[k] = descs[rep]
                    with guardar_lock:
                        ahorradas[0] += 1
            # la repetida con el mismo habla copia también la decisión; solo se pregunta de nuevo si se dijo otra cosa
            futuros = {k: llamadas.submit(juzgar, descs[k], dicho, tipo_fijo)
                       for k, (ini, d, img, dicho, rep) in enumerate(plan) if rep is None or dicho != plan[rep][3]}
            decisiones = {k: f.result() for k, f in futuros.items()}
            res = {k: (descs[k], decisiones.get(k) or decisiones[rep]) for k, (ini, d, img, dicho, rep) in enumerate(plan)}
            medidas = [calidad_fotograma(img) for ini, d, img, dicho, rep in plan]
            nitidas = sorted(m["nitidez"] for m in medidas)
            referencia = nitidas[int(len(nitidas) * 0.9)] if nitidas else 0  # el 10 % más nítido del archivo
            tomas = []
            for k, (ini, d, img, dicho, rep) in enumerate(plan):
                desc, dec = res[k]
                dec = dict(dec, usable=round(usable_medida(dec["usable"], medidas[k], referencia), 3),
                           tipo=tipo_de_apoyo(desc, dec["tipo"]))
                tomas.append({"inicio": ini, "dur": d, "descripcion": desc, **dec,
                              **({"repetida": True} if rep is not None else {})})
            return {"archivo": nombre, "foto": foto, "dur": round(dur, 2), "habla": habla, "palabras": palabras,
                    "tomas": tomas, "modelos": {k: cfg[k] for k in ("vision", "jev", "whisper")}}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    try:
        with ThreadPoolExecutor(n) as archivos_pool:
            futuros = {archivos_pool.submit(uno, nombre): nombre for nombre in pendientes}
            for f in as_completed(futuros):
                nombre = futuros[f]
                try:
                    fila = f.result()
                    with guardar_lock:
                        datos[nombre] = fila
                        tmpjson = salida + ".tmp"
                        json.dump(datos, open(tmpjson, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
                        os.replace(tmpjson, salida)  # guarda en cada archivo, sin dejarlo a medias
                    log("fila", fila)
                except Exception as e:
                    log("error", f"{nombre}: {e}")
                hechos[0] += 1
                log("progreso", (hechos[0], len(pendientes)))
                if nombre in datos:
                    log("estado", f"Listo {nombre} ({hechos[0]}/{len(pendientes)})")
                else:  # un archivo que falló no se anuncia como «Listo»: el total final no cuadra con lo visto
                    log("estado", f"No se pudo analizar {nombre} ({hechos[0]}/{len(pendientes)}); el motivo quedó en el Registro")
    finally:
        llamadas.shutdown(wait=False)
    if ahorradas[0]:
        log("estado", f"Se saltaron {ahorradas[0]} fotogramas repetidos (sin llamar a la visión)")
    return datos

def frange(a, b, s):
    while a < b:
        yield a
        a += s


# ---------------------------------------------------------------- 2. guion
def material_para_llm(datos, minimo, por_archivo=4, largo=170):
    """Resumen compacto para el modelo de texto: las mejores tomas de cada archivo, descripciones cortas,
    sin repetir tomas quietas, y lo que se dice. Menos texto = guion más rápido y más enfocado."""
    lineas = []
    for d in datos.values():
        buenas = [t for t in d["tomas"] if t["usable"] >= minimo and not t.get("repetida")]
        if not buenas:
            continue
        buenas = sorted(sorted(buenas, key=lambda t: t["usable"] * t["interes"], reverse=True)[:por_archivo],
                        key=lambda t: t["inicio"])
        prod = ""
        if d.get("producto"):
            prod = f" · producto: {d['producto']}" + (f" (${d['precio']:g})" if isinstance(d.get("precio"), (int, float)) else "")
        lineas.append(f"\n## {d['archivo']} ({'foto' if d['foto'] else 'video'}, {d['dur']} s){prod}"
                      + (f" · nota del dueño: {d['nota']}" if d.get("nota") else ""))
        for t in buenas:
            desc = " ".join(t["descripcion"].split())
            desc = desc if len(desc) <= largo else desc[:largo].rsplit(" ", 1)[0] + "…"
            lineas.append(f"- {t['inicio']}-{t['inicio'] + t['dur']:.1f}s {t['tipo']} u={t['usable']:.2f} "
                          f"i={t['interes']:.2f}: {desc}")
        for h in d["habla"]:
            lineas.append(f"  habla {h['ini']}-{h['fin']}s: \"{h['texto']}\"")
        for m in d.get("marcas", []):
            lineas.append(f"  marca del dueño en {m['t']}s: {m['texto']}")
    return "Material disponible:" + "\n".join(lineas)


def sin_cortar_frases(d, desde, hasta, maximo=12.0):
    """Si un corte cae dentro de una frase, lo mueve al borde de la frase. Primero intenta incluir la frase
    completa; si eso deja el clip más largo que «maximo», la deja fuera (corta antes o después de ella)."""
    a, b = desde, hasta
    for h in d["habla"]:
        if h["ini"] < a < h["fin"]:
            a = h["ini"]
        if h["ini"] < b < h["fin"]:
            b = h["fin"]
    if b - a > maximo and b - a > (hasta - desde) + 0.5:
        a2, b2 = desde, hasta
        for h in d["habla"]:
            if h["ini"] < a2 < h["fin"]:
                a2 = h["fin"]
            if h["ini"] < b2 < h["fin"]:
                b2 = h["ini"]
        # si una sola «frase» de Whisper ocupa todo el tramo (monólogo largo), se respeta el tramo pedido
        a, b = (a2, b2) if b2 - a2 >= 1.5 else (desde, hasta)
    a, b = max(0.0, a), min(d["dur"] - 0.05, b)
    return sin_saludo(d, a, b), b


_SALUDOS = {"hola", "holi", "holis", "buenas", "muy", "tardes", "noches", "buen", "dia", "día", "que", "qué", "tal",
            "como", "cómo", "estan", "están", "estas", "estás", "esta", "está", "ustedes", "a", "todos", "todas", "un",
            "gusto", "de", "nuevo", "verlo", "verlos", "saludos", "bendiciones", "les", "va"}
_SALUDO_SEGURO = {"hola", "holi", "holis", "buenas", "saludos"}  # solas ya son un saludo
_MULETILLAS = {"bueno", "entonces", "oye", "pues", "mmm", "eh", "este"}
_PRESENTA = re.compile(r"^(?:aquí|aqui|este es|esta es|soy|un gusto)\s+(?:\w+\s+){0,3}"
                       r"(?:drop ?audio|chiqu\w*|chicot\w*)(?: audio)?", re.I)


def _longitud_saludo(palabras):
    """Cuántas palabras ocupa al principio del clip un saludo, una presentación o una muletilla (0 si no hay)."""
    ws = [re.sub(r"[^\wáéíóúñü]", "", p["texto"].lower()) for p in palabras[:12]]
    if not ws or not ws[0]:
        return 0
    if ws[0] in _MULETILLAS and len(ws) > 1:
        return 1
    n = 0
    while n < len(ws) and ws[n] in _SALUDOS:
        n += 1
    if ws[0] in _SALUDO_SEGURO or n >= 2:
        return n
    m = _PRESENTA.match(" ".join(p["texto"] for p in palabras[:12]))
    return len(m.group(0).split()) if m else 0


def sin_saludo(d, a, b):
    """Quita del principio del clip el saludo, la presentación y la muletilla («Hola, muy buenas. ¿Cómo están?»,
    «aquí el chico de DropAudio», «Bueno, …»). Se recortan del clip y no solo del subtítulo: la regla del dueño es
    que el reel empiece hablando, sin saludar, y que no se oigan muletillas. Necesita los tiempos por palabra."""
    palabras = [p for p in d.get("palabras") or [] if p["ini"] >= a - 0.06 and p["fin"] <= b + 0.06]
    k = 0
    while k < len(palabras) and len(palabras) - k > 3:
        n = _longitud_saludo(palabras[k:])
        if not n or palabras[k + n - 1]["fin"] - a > 4.0:  # no hay saludo, o ya lleva más de 4 s
            break
        k += n
    if k < len(palabras) and b - palabras[k]["ini"] >= 1.5:
        return palabras[k]["ini"]
    return a


def habla_del_clip(d, desde, segundos):
    """Frases de Whisper que caen dentro del clip, con tiempos relativos al clip (recortadas a sus bordes)."""
    hasta, out = desde + segundos, []
    for h in (d or {}).get("habla", []):
        a, b = max(h["ini"], desde), min(h["fin"], hasta)
        if b - a > 0.2 and h.get("texto", "").strip():
            out.append({"ini": round(a - desde, 2), "fin": round(b - desde, 2), "texto": corregir(h["texto"]),
                        "completa": h["ini"] >= desde - 0.05 and h["fin"] <= hasta + 0.05})
    return out


def tiene_habla(c, minimo=0.4):
    """True si hay voz de verdad en el clip: bastante hablado (cociente `minimo`), o una frase entera en uno
    largo (la regla del cociente seco dejaba a quien hablaba poco sin sonido y sin subtítulos).
    Ahí no va voz en off inventada y sí subtitula lo que la persona dice."""
    seg = float(c.get("segundos") or 0)
    frases = [h for h in c.get("habla", []) if h.get("texto", "").strip()]
    hablado = sum(h["fin"] - h["ini"] for h in frases)
    return seg > 0 and (hablado / seg >= minimo or hablado >= 1.5)


def subtitulos(habla, por=4, minimo=0.4):
    """Parte cada frase en trozos de hasta `por` palabras repartiendo su tiempo según las letras.
    Devuelve [(inicio, duracion, texto)] relativos al clip, en orden y SIN solaparse: cada caja muestra
    lo que se avanza (y si un trozo es muy corto, se estira él solo hasta `minimo`). Las frases cortadas
    por el borde del clip también se subtitulan; llevan «…» para leerse como parte de algo más grande."""
    out, fin = [], 0.0
    for h in sorted(habla or [], key=lambda x: (x["ini"], x["fin"])):
        texto = h["texto"].strip()
        if not texto:
            continue
        pal = texto.split()
        trozos = [" ".join(pal[i:i + por]) for i in range(0, len(pal), por)]
        if not h.get("completa", True):
            trozos[0] = "… " + trozos[0]
        total = sum(map(len, trozos)) or 1
        t = max(h["ini"], fin)
        dispo = h["fin"] - t
        if dispo <= 0:  # se pisa con el trozo anterior: sin hueco, el anterior lo cubre
            continue
        for tr in trozos:
            d = max(minimo, dispo * len(tr) / total)
            out.append((round(t, 2), round(d, 2), tr))
            t += d
        fin = t
    return out


def marcar_habla_sel(sel, datos=None):
    """EL punto por el que pasan TODAS las vías (modelo, reglas, crítico, flujo clásico y los guiones editados
    a mano) para la voz real: donde alguien habla de verdad suena su voz (audio=True) y NO se le pone encima
    la voz en off de plantilla — la narración de ese clip se quita. Lo llama validar() siempre; armar_sel lo
    re-verifica al armar porque seleccion.json/serie.json pueden venir editados a mano. Con `datos` vuelve a
    medir el habla de cada clip con sus cortes actuales (un corte a mano cambia sus bordes)."""
    clips = sel.get("clips", [])
    for c in clips:
        if es_escena(c):
            continue
        d = None if (c.get("foto") or datos is None) else datos.get(c.get("archivo"))
        if d:
            a = float(c.get("desde", 0) or 0)
            b = a + float(c.get("segundos") or 0)
            if b <= a:
                b = float(c.get("hasta", d.get("dur", 0)) or 0)
            if b - a > 0:
                c["habla"] = habla_del_clip(d, a, b - a)
        c["audio"] = bool(c.get("audio")) or tiene_habla(c)
    narr = []
    for n in sel.get("narracion") or []:
        try:
            i = int(n.get("clip", -1))
        except (TypeError, ValueError):
            continue
        c = clips[i] if 0 <= i < len(clips) else None
        if c is None:
            continue  # a un clip que ya no existe no se puede colgar la voz
        if not es_escena(c) and tiene_habla(c):
            continue  # voz real en el clip: la narración de plantilla fuera
        narr.append(dict(n, clip=i))
    sel["narracion"] = narr
    return sel


def es_escena(c):
    """¿Es un clip de escena animada (y no un tramo de video/foto)?"""
    return isinstance(c, dict) and bool(c.get("escena"))


def validar_escena_clip(c, catalogo):
    """Clip de escena listo para el reel, o None: tipo y datos válidos (precios solo del catálogo de la app)
    y en un paso donde esa plantilla encaja. Forma: {"escena", "datos", "segundos", "paso"}."""
    tipo, paso = c.get("escena"), str(c.get("paso", ""))
    try:
        cat = escenas.catalogo().get(tipo) if isinstance(tipo, str) else None
    except (OSError, ValueError):
        return None
    if not cat or paso not in cat["pasos"]:
        return None
    limpio = escenas.validar_escena(tipo, c.get("datos"), catalogo or [])
    if limpio is None:
        return None
    return {"escena": tipo, "datos": limpio, "segundos": escenas.duracion(tipo, limpio), "paso": paso}


def sin_comillas(texto):
    """El gancho sin comillas ni comillas angulares: el modelo a veces devuelve «¿Pregunta?»…» y en la tarjeta
    del gancho (la portada) se lee como un error de tipeo. Un espacio de sobra y el cierre colgando también fuera."""
    return re.sub(r"\s+([.,;:!?…])", r"\1", " ".join(re.sub(r"[«»\"“”„]", "", texto or "").split())).strip(" ,;:")


def validar(sel, datos, permitidos=None, catalogo=None, escenas_ok=True):
    """Deja solo clips válidos. Los de video se ajustan para no cortar frases y no repiten un tramo ya puesto antes
    en el reel; las escenas se validan contra el catálogo de plantillas y de precios (`catalogo` = cfg["catalogo"]);
    con escenas_ok=False se descartan. La narración sigue a su clip aunque se descarten clips antes que él."""
    clips, mapa, puestos = [], {}, {}
    for i_orig, c in enumerate(sel.get("clips", [])):
        if not isinstance(c, dict):
            continue
        if es_escena(c):
            e = validar_escena_clip(c, catalogo) if escenas_ok else None
            if e:
                mapa[i_orig] = len(clips)
                clips.append(e)
            continue
        d = datos.get(c.get("archivo"))
        if permitidos is not None and c.get("archivo") not in permitidos:
            continue
        if not d:
            continue
        if d["foto"]:
            desde, hasta = 0.0, min(5.0, max(3.0, float(c.get("hasta", 4)) - float(c.get("desde", 0))))
        else:
            desde, hasta = sin_cortar_frases(d, float(c.get("desde", 0)), float(c.get("hasta", d["dur"])))
            for a0, b0 in puestos.get(c["archivo"], ()):  # pisa un tramo ya puesto: empieza donde terminó el anterior
                if hasta > a0 and desde < b0:
                    desde = b0
                    for h in d["habla"]:  # y no en mitad de la frase que estaba sonando
                        if h["ini"] < desde < h["fin"] - 0.05:
                            desde = min(h["fin"], hasta)
        if hasta - desde < 1.0:
            continue
        if not d["foto"]:
            puestos.setdefault(c["archivo"], []).append((desde, hasta))
        mapa[i_orig] = len(clips)
        clips.append({"archivo": d["archivo"], "foto": d["foto"], "desde": round(desde, 2),
                      "segundos": round(hasta - desde, 2), "paso": str(c.get("paso", "")), "motivo": c.get("motivo", ""),
                      "audio": bool(c.get("audio")),
                      "habla": [] if d["foto"] else habla_del_clip(d, desde, hasta - desde)})
    sel["clips"] = clips
    narr = []
    for n in sel.get("narracion", []):
        try:
            i = int(n.get("clip", -1))
        except (TypeError, ValueError):
            continue
        if i in mapa and n.get("texto"):
            narr.append(dict(n, clip=mapa[i]))
    sel["narracion"] = narr
    f = FORMATOS.get(sel.get("formato"), FORMATOS["asi_compras"])
    if not sel.get("gancho"):
        sel["gancho"] = f["gancho_ej"]
    sel["gancho"] = sin_comillas(sel["gancho"]) or f["gancho_ej"]
    sel.setdefault("promesa", f["promesa"])
    sel["promesa"] = sin_comillas(sel["promesa"]) or f["promesa"]
    return marcar_habla_sel(sel)  # la regla de la voz real (audio y sin voz en off encima) en UN punto, todas las vías


def lo_que_gusto(reg=None, guion=True):
    """La fórmula aprendida como texto para los prompts: la estrategia de ganchos y (si ya se midieron
    vistas) los ganchos que ganaron. Con guion=False sale solo la estrategia (chequeos, no un prompt)."""
    out = ganchos.ESTRATEGIA
    bloque = resultados.bloque_texto(reg)
    if guion and bloque:
        out += "\n\nLO QUE YA GUSTÓ (vistas medidas en reels publicados; imita esa fórmula, no la reinventes):\n" + bloque
    return out


def prompt_formato(formato, voz=True):
    f = FORMATOS.get(formato, FORMATOS["asi_compras"])
    return GUION.format(titulo=f["titulo"], estructura=f["estructura"], gancho_ej=f["gancho_ej"],
                        voz=VOZ_EN_OFF if voz else VOZ_PUNTUAL) + "\n\n" + lo_que_gusto()


MIN_REAL_CON_ESCENAS = 20  # con escenas animadas basta con esto de video real; ellas completan el reel
MAX_ESCENAS = 0.4  # las escenas no pasan del 40 % del reel: el video real es el núcleo
CTA_ESCENA = "Lo pruebas antes de pagar"


def banda_duracion(objetivo):
    """(mínimo, máximo) de la duración ideal según la duración objetivo: 35 -> 30-45, 45 -> 40-48, 60 -> 55-63.
    La interfaz (studio.html, renderGuion) usa la misma regla."""
    objetivo = int(objetivo or 35)
    return objetivo - 5, max(45, objetivo + 3)


def escenas_activas(cfg):
    """Escenas animadas: si el usuario las tiene activas (por defecto sí) y hay Node 22+ y FFmpeg."""
    return bool(cfg.get("escenas", True)) and bool(escenas.disponible()[0])


def _precios_del_plan(plan, catalogo):
    """[(nombre, precio)] que el modelo puede usar en las escenas: el producto del reel, o los productos de los
    archivos del plan si el reel no es de uno solo. Nunca precios que no estén en el catálogo de la app.
    El nombre es el COMPLETO del catálogo (el corto puede ser de varios productos: «KZ Castor Pro» Harman/Bass);
    solo si no cabe en la escena se usa el corto, y únicamente cuando no es ambiguo."""
    nombres = [plan["producto"]] if plan.get("producto") else list(plan.get("productos") or [])
    out = []
    for n in dict.fromkeys(nombres):
        pr = precio_de(n, catalogo)
        if isinstance(pr, (int, float)):
            out.append((escenas.nombre_para_escena(n, catalogo), pr))
    return out


def presupuesto_escenas(real, objetivo):
    """Segundos de escenas que el modelo puede usar: lo que falta para el objetivo, sin pasar del 40 % del reel
    (escenas <= 2/3 del video real), redondeado hacia abajo a 0,5 s. 0 si el video real ya llega al objetivo."""
    x = min(float(objetivo) - real, real * MAX_ESCENAS / (1 - MAX_ESCENAS))
    return max(0.0, int(x * 2 + 1e-9) / 2)


def prompt_escenas(plan, catalogo):
    """Sección extra del prompt del escritor cuando el plan admite escenas animadas (sale de catalogo.json)."""
    real, objetivo = float(plan.get("segundos_material") or 0), int(plan.get("objetivo") or 35)
    x, tope = presupuesto_escenas(real, objetivo), presupuesto_escenas(real, float("inf"))
    if x > 0:
        meta = (f"Usa como máximo {x:g} s de escenas en total. El objetivo es una meta, no una obligación: si con "
                f"ese presupuesto no se llega a {objetivo} s, el reel puede quedar más corto; nunca pases del "
                "presupuesto para completarlo.")
    else:
        meta = (f"El video real ya llega al objetivo: usa escenas solo si aportan (como máximo {tope:g} s en total).")
    lin = ["", "ESCENAS ANIMADAS: además del video puedes usar plantillas animadas de la marca. Tú solo eliges la "
               "plantilla y escribes sus textos; la animación ya está hecha.",
           f"- Hay {real:.0f} s de video real. La duración objetivo del reel es {objetivo} s (manda sobre el rango "
           f"de 30 a 45 s de arriba). {meta}",
           "- Plantillas (tipo · duración aprox. · pasos donde encaja · qué es · variables):"]
    for tipo, cat in escenas.catalogo().items():
        vars_ = []
        for v, c in cat["variables"].items():
            if v == "imagen":
                continue  # la imagen la pone la app, nunca el modelo
            vars_.append(f"{v} (número)" if c["tipo"] == "number" else
                         f"{v} (texto{', máx. %d' % c['max'] if c.get('max') else ''})")
        lin.append(f"  · {tipo} · {cat['dur_min']:g}-{cat['dur_max']:g} s · pasos {' | '.join(cat['pasos'])} · "
                   f"{cat['descripcion']} · {', '.join(vars_)}")
    precios = _precios_del_plan(plan, catalogo)
    lin += ["- Reglas de las escenas:",
            "  · El video real va primero y es el núcleo. El gancho SIEMPRE es video real: nunca empieces con una escena.",
            "  · Cada escena solo en uno de sus pasos.",
            f"  · Las escenas suman como máximo el {MAX_ESCENAS * 100:.0f} % del reel.",
            "  · Precios SOLO de esta lista, con el nombre (completo, tal cual) y el precio exactos: "
            + ("; ".join(f"«{n}»: ${pr:g}" for n, pr in precios) if precios else
               "(no hay precios para este reel: no uses «precio» ni «comparativa»)") + "."
            + (" «comparativa» necesita dos productos de esta lista: aquí no se puede." if len(precios) == 1 else ""),
            "  · Textos cortos en español, de 1 o 2 líneas; respeta los máximos.",
            '- Un clip de escena lleva solo {"escena": "<tipo>", "paso": "...", "datos": {<variables>}} '
            "(sin archivo, desde ni hasta). La voz en off puede seguir sobre la escena: no repitas su texto palabra "
            "por palabra."]
    return "\n".join(lin)


def guion_por_reglas(datos, minimo, formato="asi_compras", plan=None, catalogo=None):
    """Respaldo sin modelo de texto: la mejor toma para cada paso del formato, sin repetir tramos.
    Junta tomas buenas seguidas del mismo archivo (hasta ~6 s) para que el reel no quede demasiado corto.
    Si el plan admite escenas y falta duración para el objetivo, cierra con «precio» (si el producto tiene
    precio en el catálogo) y «cta»."""
    tomas = sorted(((d, t) for d in datos.values() for t in d["tomas"] if t["usable"] >= minimo),
                   key=lambda x: x[1]["usable"] * x[1]["interes"] * (0.4 if x[1].get("repetida") else 1), reverse=True)
    usados, clips = set(), []
    for paso, tipos in FORMATOS.get(formato, FORMATOS["asi_compras"])["reglas"]:
        for d, t in tomas:
            if t["tipo"] in tipos and (d["archivo"], t["inicio"]) not in usados:
                usados.add((d["archivo"], t["inicio"]))
                hasta = t["inicio"] + t["dur"]
                for s in sorted(d["tomas"], key=lambda x: x["inicio"]):  # alargar con las tomas buenas siguientes
                    if s["inicio"] >= hasta - 0.01 and s["inicio"] < hasta + 0.01 and s["usable"] >= minimo \
                            and not s.get("repetida") and hasta - t["inicio"] < 8 and (d["archivo"], s["inicio"]) not in usados:
                        usados.add((d["archivo"], s["inicio"])); hasta = s["inicio"] + s["dur"]
                clips.append({"archivo": d["archivo"], "desde": t["inicio"], "hasta": hasta,
                              "paso": paso, "motivo": f"{TIPOS.get(t['tipo'], t['tipo'])} (reglas)"})
                break
    if plan and plan.get("escenas"):
        clips += _escenas_de_relleno(plan, catalogo, sum(c["hasta"] - c["desde"] for c in clips))
    return {"clips": clips, "narracion": []}


def _escenas_de_relleno(plan, catalogo, real):
    """Escenas «precio» y «cta» para acercar el reel al objetivo, sin pasar del 40 % en escenas."""
    candidatas = []
    pr = precio_de(plan.get("producto"), catalogo) if plan.get("producto") else None
    if isinstance(pr, (int, float)):
        candidatas.append(("precio", {"producto": escenas.nombre_para_escena(plan["producto"], catalogo), "precio": pr,
                                      "detalle": "7 días de garantía · pagas al probar"}))
    candidatas.append(("cta", {"linea": CTA_ESCENA}))
    out, esc = [], 0.0
    for tipo, d in candidatas:
        if real + esc >= float(plan.get("objetivo") or 35):
            break
        limpio = escenas.validar_escena(tipo, d, catalogo or [])
        if limpio is None:
            continue
        seg = escenas.duracion(tipo, limpio)
        if esc + seg > MAX_ESCENAS * (real + esc + seg):
            continue
        out.append({"escena": tipo, "paso": "cta", "datos": limpio})
        esc += seg
    return out


MIN_MATERIAL = 35  # segundos de tomas buenas para que valga la pena un reel
PARTE_TIPO = 0.35  # un tipo de toma cuenta en un archivo si pesa al menos este tanto como el tipo principal
# Al repartir el material (cada archivo va a un solo reel) estos formatos escogen primero. «Reacciones reales» es
# el que más vistas ha dado (reel26) y el dueño graba pensando en él; el orden de la interfaz no cambia.
PRIORIDAD_PLAN = ["reacciones"]


def planear_serie(datos, minimo, formatos, max_por=2, escenas=False, objetivo=35):
    """Reparte los ARCHIVOS entre varios reels: cada archivo va a un solo reel (no se repite material).
    Cada archivo cuenta como el tipo de toma que más pesa en él (o el que le puso el dueño).
    Unboxing y Review son de UN producto: no mezclan modelos ni precios. Devuelve (planes, avisos).
    Con escenas=True (activas y disponibles: ver escenas_activas) basta con MIN_REAL_CON_ESCENAS s de video real:
    las escenas animadas completan hasta «objetivo» s. Cada plan guarda "objetivo" y "escenas"."""
    minimo_real = MIN_REAL_CON_ESCENAS if escenas else MIN_MATERIAL
    info = []
    for d in datos.values():
        buenas = [t for t in d["tomas"] if t["usable"] >= minimo]
        if not buenas:
            continue
        peso = {}
        for t in buenas:
            peso[t["tipo"]] = peso.get(t["tipo"], 0) + t["usable"] * (0.5 + t["interes"]) * t["dur"]
        tipo = max(peso, key=peso.get)
        # Tipos fuertes del archivo: los que pesan al menos PARTE_TIPO de lo que pesa el principal. Un archivo largo
        # de entregas tiene tomas de todo, y contar solo el tipo dominante dejaba fuera, p. ej., sus tomas del
        # cliente probando el producto.
        fuertes = sorted((t for t, p in peso.items() if p >= PARTE_TIPO * peso[tipo]), key=peso.get, reverse=True)
        info.append({"archivo": d["archivo"], "tipo": tipo, "tipos": fuertes, "peso": peso[tipo], "producto": d.get("producto"),
                     "seg": sum(t["dur"] for t in buenas)})
    info.sort(key=lambda x: x["peso"], reverse=True)
    usados, usados_edu, planes, avisos, cuenta = set(), set(), [], [], {}

    def sirve(x, tipos):  # el archivo vale para esos tipos de toma si alguno de sus tipos fuertes lo es
        return any(t in tipos for t in x["tipos"])

    def armar_plan(fk, f, nucleo, apoyo, producto):
        elegidos, seg = [], 0.0
        for x in nucleo:  # el corazón del reel
            if seg >= 30 or len(elegidos) >= 7:
                break
            elegidos.append(x); seg += x["seg"]
        for x in apoyo:  # lo completa hasta tener material de sobra
            if seg >= 60 or len(elegidos) >= 11:
                break
            elegidos.append(x); seg += x["seg"]
        if seg < minimo_real:  # menos de esto sale un reel corto que no engancha
            return None, seg
        (usados_edu if f.get("reusa") else usados).update(x["archivo"] for x in elegidos)
        cuenta[fk] = cuenta.get(fk, 0) + 1
        return {"formato": fk, "n": cuenta[fk], "producto": producto, "archivos": [x["archivo"] for x in elegidos],
                "productos": [p for p in dict.fromkeys(x["producto"] for x in elegidos) if p],
                "segundos_material": round(seg, 1), "objetivo": objetivo, "escenas": bool(escenas)}, seg

    orden = [fk for fk in PRIORIDAD_PLAN if fk in formatos] + [fk for fk in formatos if fk not in PRIORIDAD_PLAN]
    for ronda in range(max_por):
        for fk in orden:
            f = FORMATOS.get(fk)
            if not f:
                continue
            # el educativo puede volver a usar tomas de los otros reels del mismo producto: cuenta otra historia
            libres = [x for x in info if x["archivo"] not in (usados_edu if f.get("reusa") else usados)]
            nucleo = [x for x in libres if sirve(x, f["nucleo"])]
            if not nucleo:
                if ronda == 0:
                    avisos.append(f"{f['titulo']}: no hay tomas de {' / '.join(TIPOS_CORTO[t] for t in f['nucleo'])}. "
                                  "Graba ese tipo de toma o etiqueta un archivo con ese tipo.")
                continue
            if f.get("por_producto"):
                # un reel por producto; los archivos sin producto se juntan solo entre ellos
                for prod in dict.fromkeys(x["producto"] for x in nucleo):
                    ya = usados_edu if f.get("reusa") else usados
                    nuc = [x for x in nucleo if x["producto"] == prod and x["archivo"] not in ya]
                    apo = [x for x in libres if sirve(x, f["apoyo"]) and x["producto"] == prod
                           and x["archivo"] not in ya and x not in nuc]
                    plan, seg = armar_plan(fk, f, nuc, apo, prod)
                    if plan:
                        planes.append(plan)
                    elif ronda == 0:
                        avisos.append(f"{f['titulo']} {prod or '(sin producto)'}: solo hay {seg:.0f} s de tomas "
                                      f"buenas (mínimo {minimo_real} s); no lo armo para que no salga corto.")
            else:
                apo = [x for x in libres if sirve(x, f["apoyo"])]
                plan, seg = armar_plan(fk, f, nucleo, apo, None)
                if plan:
                    planes.append(plan)
                elif ronda == 0:
                    avisos.append(f"{f['titulo']}: solo hay {seg:.0f} s de tomas buenas (mínimo {minimo_real} s); no lo armo.")
    return planes, avisos


# ---------------------------------------------------------------- 2b. el crítico
CRITICO = """Eres el editor más exigente de reels de DropAudio CCS (audífonos KZ en Venezuela). Te pasan el guion de UN
reel de formato «{titulo}», clip por clip, con lo que se ve, lo que se dice y la voz en off. Revísalo como alguien que
quiere que la gente lo vea completo y compre. Pregúntate:
- ¿El primer segundo engancha? ¿El gancho tiene que ver con lo que se ve?
- ¿El orden tiene sentido? (caja cerrada antes que abierta, conectar antes que escuchar, nada que salte hacia atrás)
- ¿Se ve el producto lo suficiente, de cerca? ¿Hay planos quietos o repetidos que aburren?
- ¿Dura 30-45 s? Si es más corto, no genera engagement.
- ¿La voz en off cuenta una historia y explica algo útil, o solo describe lo obvio? ¿Respeta los momentos con habla?
- ¿Los textos en pantalla (pasos) coinciden con lo que se ve en ese clip?
- ¿Hay precios o datos inventados?
Si se puede mejorar con el MISMO material, devuelve el guion corregido completo (mismos archivos, puedes reordenar,
quitar, cambiar tiempos, pasos y narración). Si el material no da para un buen reel, di «descartar».
Responde SOLO con JSON: {{"puntaje": 0-10, "veredicto": "publicar|mejorar|descartar", "problemas": ["..."],
 "guion": {{...mismo formato del guion...}} o null}}"""

CRITICO_ESCENAS = """
Este reel puede llevar ESCENAS ANIMADAS de la marca (clips «ESCENA <tipo>»: una plantilla con textos, sin archivo).
La duración objetivo es {objetivo} s, pero es una meta, no una obligación: si hay poco video real y las escenas ya
están cerca del 40 %, que el reel quede por debajo del objetivo está bien (no lo penalices ni agregues escenas).
Revisa también: ¿el gancho es video real?, ¿las escenas no pasan del 40 % del reel?, ¿cada escena está en un paso
donde encaja?, ¿sus textos y precios son correctos? En el guion corregido, una escena se escribe {{"escena": "<tipo>", "paso": "...", "datos": {{...las mismas variables...}}}}."""

ESQUEMA_CRITICA = {
    "type": "object", "required": ["puntaje", "veredicto", "problemas"],
    "properties": {"puntaje": {"type": "number"}, "veredicto": {"type": "string", "enum": ["publicar", "mejorar", "descartar"]},
                   "problemas": {"type": "array", "maxItems": 8, "items": {"type": "string"}},
                   "guion": {"anyOf": [ESQUEMA_GUION, {"type": "null"}]}}}
ESQUEMA_CRITICA_VIDEO = dict(ESQUEMA_CRITICA, properties=dict(
    ESQUEMA_CRITICA["properties"], guion={"anyOf": [ESQUEMA_GUION_VIDEO, {"type": "null"}]}))


def texto_escena(c):
    """«producto=KZ Castor Pro, precio=$13, detalle=…» (sin la imagen, que la pone la app)."""
    partes = []
    for k, v in (c.get("datos") or {}).items():
        if k == "imagen":
            continue
        partes.append(f"{k}=${v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else f"{k}={v}")
    return ", ".join(partes)


def guion_en_texto(sel, datos):
    """El guion clip por clip, como lo vería un editor: qué se ve, qué se dice y qué narra la voz."""
    f = FORMATOS.get(sel.get("formato"), FORMATOS["asi_compras"])
    pasos = {"gancho": "GANCHO", "cta": "CTA", **{k: f"{f['kicker']} 0{k} · {v}" for k, v in f["pasos"].items()}}
    lin, t = [f"Gancho en pantalla: «{sel.get('gancho', '')}» / {sel.get('promesa', '')}"], 0.0
    for i, c in enumerate(sel["clips"]):
        if es_escena(c):  # escena animada: se describe por sus textos
            narr = " ".join(n["texto"] for n in sel.get("narracion", []) if int(n["clip"]) == i)
            lin.append(f"{i}. [{t:.1f}-{t + c['segundos']:.1f}s] {pasos.get(c['paso'], c['paso'] or '-')} · "
                       f"ESCENA {c['escena']} ({c['segundos']:.1f} s): {texto_escena(c)}"
                       + (f"\n   voz en off: «{narr}»" if narr else ""))
            t += c["segundos"]
            continue
        d = datos.get(c["archivo"], {}); a, b = c["desde"], c["desde"] + c["segundos"]
        tomas = [x for x in d.get("tomas", []) if x["inicio"] < b and x["inicio"] + x["dur"] > a]
        ve = " / ".join(dict.fromkeys(" ".join(x["descripcion"].split())[:140] for x in tomas[:2])) or "(sin descripción)"
        quieto = sum(x["dur"] for x in tomas if x.get("repetida"))
        dicho = " ".join(h["texto"] for h in d.get("habla", []) if h["fin"] > a and h["ini"] < b)
        narr = " ".join(n["texto"] for n in sel.get("narracion", []) if int(n["clip"]) == i)
        lin.append(f"{i}. [{t:.1f}-{t + c['segundos']:.1f}s] {pasos.get(c['paso'], c['paso'] or '-')} · {c['archivo']} "
                   f"{a:.1f}-{b:.1f}s · {tomas[0]['tipo'] if tomas else '?'}{' · FOTO' if c.get('foto') else ''}"
                   f"{f' · {quieto:.0f}s quieto' if quieto else ''}{' · audio original' if c.get('audio') else ''}\n"
                   f"   se ve: {ve}" + (f"\n   se dice: «{dicho}»" if dicho else "") + (f"\n   voz en off: «{narr}»" if narr else ""))
        t += c["segundos"]
    lin.append(f"Duración total: {t:.1f} s")
    return "\n".join(lin)


def chequeos(sel, datos, voz=True):
    """Revisión sin IA: lo que se puede medir. Devuelve (problemas, graves).
    La duración cuenta las escenas animadas; lo demás (planos quietos, tramos repetidos, fotos) mira solo el video."""
    probs, graves = [], 0
    dur = sum(c["segundos"] for c in sel["clips"])
    lo, hi = banda_duracion(sel.get("objetivo"))
    tope = hi + 5  # con objetivo 60 s, 65 s no es «largo»
    esc_seg = sum(c["segundos"] for c in sel["clips"] if es_escena(c))
    # Reel rescatado: poco video real y las escenas ya en el tope del 40 %. Quedar bajo el objetivo es lo esperado
    # (el objetivo es una meta); si el video real no alcanza el mínimo, eso se avisa aparte.
    rescatado = esc_seg > 0 and dur and esc_seg / dur >= MAX_ESCENAS - 0.02
    if dur < 20 and not rescatado:
        probs.append(f"Dura {dur:.0f} s: demasiado corto, no va a enganchar (apunta a {lo}-{hi} s)."); graves += 3
    elif dur < 25 and not rescatado:
        probs.append(f"Dura {dur:.0f} s: muy corto para enganchar (apunta a {lo}-{hi} s)."); graves += 2
    elif dur > tope:
        probs.append(f"Dura {dur:.0f} s: largo; recorta a {lo}-{hi} s."); graves += 1
    vistos, tramos, prod_seg, fotos = set(), [], 0.0, 0.0
    for i, c in enumerate(sel["clips"]):
        if es_escena(c):
            continue
        d = datos.get(c["archivo"], {}); a, b = c["desde"], c["desde"] + c["segundos"]
        tomas = [x for x in d.get("tomas", []) if x["inicio"] < b and x["inicio"] + x["dur"] > a]
        if any(x["tipo"] in ("producto_detalle", "unboxing", "prueba_sonido") for x in tomas):
            prod_seg += c["segundos"]
        quieto = sum(min(b, x["inicio"] + x["dur"]) - max(a, x["inicio"]) for x in tomas if x.get("repetida"))
        if quieto > 5:
            probs.append(f"Clip {i} ({c['archivo']}): {quieto:.0f} s de plano quieto; acórtalo o cúbrelo con voz."); graves += 1
        clave = (c["archivo"], round(a))
        if clave in vistos:
            probs.append(f"Clip {i}: repite un tramo ya usado."); graves += 1
        for arc, aa, bb, j in tramos:  # dos clips del mismo archivo que se pisan (p. ej. 2-8 s y 5-11 s): plano repetido
            solapa = min(b, bb) - max(a, aa)
            if arc == c["archivo"] and solapa > 0.5:
                probs.append(f"Clip {i}: repite {solapa:.1f} s del tramo del clip {j} (mismo archivo)."); graves += 1
                break
        tramos.append((c["archivo"], a, b, i))
        vistos.add(clave)
        if c.get("foto"):
            fotos += c["segundos"]
    if sel.get("formato") in ("unboxing", "review", "educativo") and prod_seg < 10:
        probs.append(f"El producto se ve solo {prod_seg:.0f} s; muéstralo más de cerca."); graves += 1
    if dur and fotos / dur > 0.4:
        probs.append("Más del 40 % son fotos; se siente estático."); graves += 1
    escs = [(i, c) for i, c in enumerate(sel["clips"]) if es_escena(c)]
    if escs:
        esc_seg = sum(c["segundos"] for _, c in escs)
        real = dur - esc_seg
        if real < MIN_REAL_CON_ESCENAS:
            probs.append(f"Solo {real:.0f} s de video real (mínimo {MIN_REAL_CON_ESCENAS} s): las escenas no "
                         "sostienen el reel solas."); graves += 3
        if dur and esc_seg / dur > MAX_ESCENAS:
            probs.append(f"Las escenas animadas ocupan {esc_seg / dur * 100:.0f} % del reel (máximo "
                         f"{MAX_ESCENAS * 100:.0f} %); usa más video real."); graves += 1
        try:
            cat = escenas.catalogo()
        except (OSError, ValueError):
            cat = {}
        for i, c in escs:
            permitidos = (cat.get(c["escena"]) or {}).get("pasos", [])
            if c.get("paso") not in permitidos:
                probs.append(f"Clip {i}: la escena «{c['escena']}» no va en el paso «{c.get('paso') or '-'}» "
                             f"(solo en {', '.join(permitidos) or 'ninguno'})."); graves += 1
        if escs[0][0] == 0:
            probs.append("El reel empieza con una escena: el gancho tiene que ser video real."); graves += 1
    # ---- la fórmula de los ganchos que ya ganaron vistas (además de lo técnico) ----
    gan = " ".join((sel.get("gancho") or "").split())
    if sel.get("producto"):  # NUNCA abrir con el producto: que sienta el problema o abra la historia primero
        for nom in dict.fromkeys([sel["producto"], nombre_corto(sel["producto"])]):
            nom = " ".join(nom.split()).lower()
            if nom and gan.lower().startswith(nom):
                probs.append(f"El gancho abre con «{nom}»: primera regla, el problema o la historia van ANTES del producto.")
                graves += 1
                break
    m = re.search(r"\b([2-5])\s*(cosas|datos|razones|señales|errores|motivos|puntos|claves|tips)\b",
                  (gan + " " + (sel.get("promesa") or "")).lower())
    if m:  # promesa contada: si el gancho promete N, en pantalla salen exactamente N (numeros, sin saltos)
        dados = len({c["paso"] for c in sel["clips"] if str(c.get("paso", "")).isdigit()})
        if dados != int(m.group(1)):
            probs.append(f"El gancho promete {m.group(1)} {m.group(2)} y muestra {dados}: la promesa contada se cumple exacta.")
            graves += 1
    if sel.get("formato") == "reacciones" and sel["clips"]:  # el formato ganador: su fórmula se puede medir
        c0 = sel["clips"][0]
        if not es_escena(c0):
            d0 = datos.get(c0["archivo"], {}) or {}
            a, b = c0["desde"], c0["desde"] + c0["segundos"]
            tipos0 = {x["tipo"] for x in d0.get("tomas", []) if x["inicio"] < b and x["inicio"] + x["dur"] > a}
            if not (c0.get("habla") or tipos0 & {"persona", "prueba_sonido"}):
                probs.append("«Reacciones reales» abre con la pregunta del cliente o con Daniel a cámara (voz y cara reales).")
                graves += 2
        mitad = len(sel["clips"]) // 2
        if not any(c.get("audio") for c in sel["clips"][mitad:]):
            probs.append("El bucle del gancho no se cierra: la reacción del cliente (su voz real) tiene que sonar en la segunda mitad.")
            graves += 1
    nums = [int(c["paso"]) for c in sel["clips"] if str(c.get("paso", "")).isdigit()]
    if any(b < a for a, b in zip(nums, nums[1:])):
        probs.append("Los pasos van desordenados (un paso vuelve atrás)."); graves += 1
    if voz:  # una escena ya es texto en pantalla: no cuenta como hueco sin voz
        sin_habla = [i for i, c in enumerate(sel["clips"]) if not c.get("audio") and not es_escena(c)]
        con_voz = {int(n["clip"]) for n in sel.get("narracion", [])}
        faltan = sum(sel["clips"][i]["segundos"] for i in sin_habla if i not in con_voz)
        if faltan > dur * 0.5:
            probs.append(f"{faltan:.0f} s sin voz en off ni audio útil: quedan huecos."); graves += 1
    return probs, graves


def revisar(sel, datos, permitidos, cfg, log, titulo):
    """El crítico: primero lo medible; luego (si hay modelo de texto) un editor exigente que puede corregir el guion."""
    voz = cfg.get("voz_en_off", True)
    probs, graves = chequeos(sel, datos, voz)
    rev = {"puntaje": max(0, 10 - 2 * graves),
           "veredicto": "publicar" if graves == 0 else "descartar" if graves >= 3 else "mejorar",
           "problemas": probs, "corregido": False, "por": "reglas"}
    con_escenas = bool(sel.get("escenas")) or any(es_escena(c) for c in sel["clips"])
    if cfg["escritor"] != "(reglas, sin IA)" and cfg.get("critico", True):
        try:
            log("estado", f"{titulo}: el crítico está revisando…")
            sistema = CRITICO.format(titulo=titulo) + "\n\n" + lo_que_gusto()
            if con_escenas:
                sistema += CRITICO_ESCENAS.format(objetivo=int(sel.get("objetivo") or 35))
            crit = escribir_guion(guion_en_texto(sel, datos) + ("\n\nProblemas medidos: " + " ".join(probs) if probs else ""),
                                  cfg["escritor"], lambda t, x: None, sistema=sistema,
                                  esquema=ESQUEMA_CRITICA if con_escenas else ESQUEMA_CRITICA_VIDEO, limite=300)
            rev.update(puntaje=float(crit.get("puntaje", rev["puntaje"])), veredicto=crit.get("veredicto", rev["veredicto"]),
                       problemas=list(dict.fromkeys(probs + list(crit.get("problemas") or []))), por="crítico")
            nuevo = crit.get("guion")
            if rev["veredicto"] == "mejorar" and isinstance(nuevo, dict) and nuevo.get("clips"):
                cand = validar(dict(nuevo, formato=sel.get("formato"), objetivo=sel.get("objetivo")), datos, permitidos,
                               catalogo=cfg.get("catalogo", []), escenas_ok=con_escenas)
                p2, g2 = chequeos(cand, datos, voz)
                if cand["clips"] and g2 <= graves:  # solo si no empeora lo medible
                    for k in ("gancho", "promesa", "clips", "narracion"):
                        sel[k] = cand[k]
                    rev.update(corregido=True, problemas_despues=p2)
        except Exception as e:
            log("error", f"{titulo}: el crítico no respondió ({e}); queda la revisión por reglas.")
    sel["revision"] = rev
    log("estado", f"{titulo}: {rev['puntaje']:.0f}/10 · {rev['veredicto']}" + (" (corregido)" if rev["corregido"] else ""))
    return sel


def hacer_serie(carpeta, cfg, log):
    """Paso 2 en modo serie: varios reels separados por formato, cada uno con su guion y su material."""
    from concurrent.futures import ThreadPoolExecutor
    datos = json.load(open(os.path.join(carpeta, "analisis.json"), encoding="utf-8"))
    datos = aplicar_etiquetas(datos, leer_etiquetas(carpeta), cfg.get("catalogo", []))
    formatos = [f for f in cfg.get("formatos", ORDEN_FORMATOS) if f in FORMATOS] or ORDEN_FORMATOS
    activas = escenas_activas(cfg)
    planes, avisos = planear_serie(datos, cfg["minimo"], formatos, int(cfg.get("max_por_formato", 2)),
                                   escenas=activas, objetivo=int(cfg.get("duracion_objetivo", 35) or 35))
    for a in avisos:
        log("error", a)
    if not planes:
        raise RuntimeError("No alcanza el material para ningún reel. Revisa el mínimo «usable» o analiza más tomas.")
    prefijo = (cfg.get("nombre") or "reel").strip() or "reel"
    def titulo_de(p):
        return f"{FORMATOS[p['formato']]['titulo']} · {p['producto']}" if p.get("producto") \
            else f"{FORMATOS[p['formato']]['titulo']} {p['n']}"
    log("estado", f"Escribiendo {len(planes)} reels: " + ", ".join(titulo_de(p) for p in planes))
    log("progreso", (0, len(planes)))
    hechos = [0]; lock = threading.Lock()

    def uno(plan):
        sub = {a: datos[a] for a in plan["archivos"]}
        titulo = titulo_de(plan)
        catalogo = cfg.get("catalogo", [])

        def reglas():
            return guion_por_reglas(sub, cfg["minimo"], plan["formato"], plan=plan, catalogo=catalogo)
        if cfg["escritor"] == "(reglas, sin IA)":
            sel = reglas()
        else:
            try:
                cab = ""
                if plan.get("producto"):
                    pr = precio_de(plan["producto"], cfg.get("catalogo", []))
                    cab = (f"Este reel es SOLO del {plan['producto']} (en pantalla dile «{nombre_corto(plan['producto'])}»)"
                           + (f", precio ${pr:g}" if isinstance(pr, (int, float)) else "") + ". No nombres otros modelos.\n")
                    info = next((x for x in cfg.get("productos_info", [])
                                 if x.get("nombre", "").lower() == plan["producto"].lower()), None)
                    if info:
                        cab += "Datos del producto (reales, de la tienda): " + " ".join(
                            str(info[k]) for k in ("descripcion", "ideal_para", "badge") if info.get(k)) + "\n"
                sistema = prompt_formato(plan["formato"], cfg.get("voz_en_off", True))
                if plan.get("escenas"):
                    sistema += prompt_escenas(plan, catalogo)
                sel = escribir_guion(cab + material_para_llm(sub, cfg["minimo"]), cfg["escritor"],
                                     lambda t, x: log(t, f"{titulo}: {x}"), formato=plan["formato"],
                                     voz=cfg.get("voz_en_off", True), sistema=sistema,
                                     esquema=ESQUEMA_GUION if plan.get("escenas") else ESQUEMA_GUION_VIDEO)
            except Exception as e:
                log("error", f"{titulo}: el modelo falló ({e}). Uso reglas; puedes editarlo.")
                sel = reglas()
        sel["formato"], sel["titulo"], sel["producto"] = plan["formato"], titulo, plan.get("producto")
        sel["escenas"], sel["objetivo"] = bool(plan.get("escenas")), plan.get("objetivo", 35)
        sel["archivos_plan"] = plan["archivos"]
        slug = re.sub(r"[^a-z0-9]+", "_", (plan.get("producto") or "").lower()).strip("_")
        sel["nombre"] = f"{prefijo}_{plan['formato']}_{slug + '_' if slug else ''}{plan['n']:02d}"
        prod, f = plan.get("producto"), FORMATOS[plan["formato"]]
        if prod and not sel.get("gancho") and f.get("gancho_prod"):  # reglas: gancho y promesa con el modelo
            sel["gancho"] = f["gancho_prod"].format(p=nombre_corto(prod))
            pr = precio_de(prod, cfg.get("catalogo", []))
            sel.setdefault("promesa", f"{nombre_corto(prod)} · ${pr:g} ↓" if isinstance(pr, (int, float)) else f["promesa"])
        sel = validar(sel, datos, set(plan["archivos"]), catalogo=catalogo, escenas_ok=sel["escenas"])
        if not any(not es_escena(c) for c in sel["clips"]):  # el modelo devolvió algo inservible: reglas
            sel.update(validar(dict(reglas(), formato=plan["formato"]), datos, set(plan["archivos"]),
                               catalogo=catalogo, escenas_ok=sel["escenas"]))
        if cfg.get("voz_en_off", True) and not sel.get("narracion"):  # reglas (o el modelo falló): voz en off básica
            sel["narracion"] = narracion_de_plantilla(sel, plan["formato"], prod, catalogo)
        revisar(sel, datos, set(plan["archivos"]), cfg, log, titulo)
        with lock:
            hechos[0] += 1
        log("progreso", (hechos[0], len(planes)))
        return sel

    with ThreadPoolExecutor(min(3, len(planes))) as ex:
        videos = list(ex.map(uno, planes))
    videos = [v for v in videos if v["clips"]]
    for v in videos:
        r = v.get("revision", {})
        if r.get("veredicto") == "descartar":
            avisos.append(f"{v['titulo']}: el crítico lo descarta ({r.get('puntaje', 0):.0f}/10). "
                          + (r["problemas"][0] if r.get("problemas") else "") + " Quítalo o graba más material.")
            log("error", avisos[-1])
    videos.sort(key=lambda v: -float(v.get("revision", {}).get("puntaje", 0)))  # los mejores primero
    serie = {"videos": videos, "avisos": avisos}
    guardar_serie(carpeta, serie)
    return serie


def revisar_serie(carpeta, cfg, log):
    """Vuelve a pasar el crítico por todos los reels (por ejemplo, después de editarlos a mano)."""
    datos = aplicar_etiquetas(json.load(open(os.path.join(carpeta, "analisis.json"), encoding="utf-8")),
                              leer_etiquetas(carpeta), cfg.get("catalogo", []))
    serie = leer_serie(carpeta, cfg.get("nombre", "reel_auto_01"))
    if not serie or not serie.get("videos"):
        raise RuntimeError("No hay guiones que revisar.")
    for k, v in enumerate(serie["videos"]):
        log("progreso", (k, len(serie["videos"])))
        permitidos = {c["archivo"] for c in v["clips"] if not es_escena(c)} | set(v.get("archivos_plan", []))
        revisar(v, datos, permitidos, cfg, log, v.get("titulo", f"Reel {k + 1}"))
    log("progreso", (len(serie["videos"]), len(serie["videos"])))
    guardar_serie(carpeta, serie)
    return serie


def guardar_serie(carpeta, serie):
    tmp = os.path.join(carpeta, "serie.json.tmp")
    json.dump(serie, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(carpeta, "serie.json"))


def leer_serie(carpeta, nombre_defecto="reel_auto_01"):
    """serie.json; si solo existe el seleccion.json de antes, lo muestra como un reel «Así compras»."""
    p = os.path.join(carpeta, "serie.json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    p = os.path.join(carpeta, "seleccion.json")
    if os.path.exists(p):
        sel = json.load(open(p, encoding="utf-8"))
        sel.setdefault("formato", "asi_compras"); sel.setdefault("titulo", "Así compras 1")
        sel.setdefault("nombre", nombre_defecto)
        return {"videos": [sel], "avisos": []}
    return None


def hacer_guion(carpeta, cfg, log):
    """Un solo reel «Así compras» (modo clásico; lo usa la interfaz Tkinter)."""
    datos = json.load(open(os.path.join(carpeta, "analisis.json"), encoding="utf-8"))
    if cfg["escritor"] == "(reglas, sin IA)":
        sel = guion_por_reglas(datos, cfg["minimo"])
    else:
        log("estado", f"Enviando las tomas a {cfg['escritor']}…")
        try:
            sel = escribir_guion(material_para_llm(datos, cfg["minimo"]), cfg["escritor"], log)
        except Exception as e:  # nunca dejar el paso colgado: si el modelo falla, guion por reglas
            log("error", f"{cfg['escritor']} no pudo escribir el guion ({e}). Uso el guion por reglas; puedes editarlo.")
            sel = guion_por_reglas(datos, cfg["minimo"])
    sel = validar(sel, datos)
    json.dump(sel, open(os.path.join(carpeta, "seleccion.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return sel


# ---------------------------------------------------------------- textos de marca (PNG)
# Área segura de un reel de Instagram en 1080x1920: fuera de ella la interfaz tapa el contenido (arriba el
# buscador y la cámara; abajo el usuario, el caption y el audio; a la derecha, de media pantalla hacia abajo,
# los botones de me gusta / comentar / compartir). Todo texto del reel va dentro.
SEGURA = {"x0": 60, "x1": 1020, "y0": 250, "y1": 1500, "botones_x": 900, "botones_y": 1100}
NEG, CARD, ORO, ORO2, HUESO, ROJO = (9, 8, 7), (12, 11, 9), (205, 168, 96), (226, 190, 114), (244, 241, 235), (255, 138, 107)
FUENTES = {"SG.ttf": "https://github.com/google/fonts/raw/main/ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf",
           "PJ.ttf": "https://github.com/google/fonts/raw/main/ofl/plusjakartasans/PlusJakartaSans%5Bwght%5D.ttf"}


def fuente(nombre, size, peso):
    from PIL import ImageFont
    path = os.path.join(rutas.datos(), "fonts", nombre)  # caché: sobrevive a las actualizaciones
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        urllib.request.urlretrieve(FUENTES[nombre], path)
    f = ImageFont.truetype(path, size)
    f.set_variation_by_axes([peso])
    return f


def png_gancho(texto, promesa, dest):
    from PIL import Image, ImageDraw, ImageFilter
    W = 1080
    im = Image.new("RGBA", (W, 1920), (0, 0, 0, 0)); d = ImageDraw.Draw(im); ft = fuente("SG.ttf", 88, 700)
    lineas, linea = [], ""
    for p in texto.split():
        if d.textlength((linea + " " + p).strip(), font=ft) > 840 and linea:
            lineas.append(linea); linea = p
        else:
            linea = (linea + " " + p).strip()
    lineas.append(linea)
    ancho = max(d.textlength(l, font=ft) for l in lineas) + 110; alto = 70 + 115 * len(lineas)
    x0, y0 = (W - ancho) / 2, 250
    sombra = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra).rounded_rectangle((x0, y0, x0 + ancho, y0 + alto), 34, fill=(0, 0, 0, 150))
    im = Image.alpha_composite(im, sombra.filter(ImageFilter.GaussianBlur(28))); d = ImageDraw.Draw(im)
    d.rounded_rectangle((x0, y0, x0 + ancho, y0 + alto), 34, fill=HUESO)
    for i, l in enumerate(lineas):
        d.text((W / 2, y0 + 92 + i * 115), l, font=ft, fill=NEG, anchor="mm")
    xs = W / 2 - d.textlength(lineas[-1], font=ft) / 2; ys = y0 + 92 + (len(lineas) - 1) * 115 + 50
    d.rectangle((xs, ys, xs + d.textlength(lineas[-1].split()[0], font=ft), ys + 10), fill=ROJO)
    if promesa:
        fs = fuente("PJ.ttf", 40, 700); w = d.textlength(promesa, font=fs) + 70; y = y0 + alto + 30
        d.rounded_rectangle(((W - w) / 2, y, (W + w) / 2, y + 80), 40, fill=NEG + (225,), outline=ORO, width=3)
        d.text((W / 2, y + 40), promesa, font=fs, fill=ORO2, anchor="mm")
    im.save(dest)


def png_paso(num, titulo, dest, kicker="PASO"):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    a, b = fuente("PJ.ttf", 30, 700), fuente("SG.ttf", 60, 700)
    w = max(d.textlength(f"{kicker} 0{num}", font=a), d.textlength(titulo, font=b)) + 120
    y = SEGURA["y0"] + 10  # dentro del área segura de Instagram (arriba van el buscador y la cámara)
    d.rounded_rectangle((70, y, 70 + w, y + 170), 30, fill=CARD + (235,), outline=ORO, width=3)
    d.rectangle((70, y + 30, 78, y + 140), fill=ORO)
    d.text((112, y + 32), f"{kicker} 0{num}", font=a, fill=ORO); d.text((112, y + 70), titulo, font=b, fill=HUESO)
    im.save(dest)


def png_cta(dest):
    from PIL import Image, ImageDraw
    # y0 = 590: la tarjeta entera (590-1090) queda por encima de los botones y del caption de Instagram
    W = 1080; im = Image.new("RGBA", (W, 1920), (0, 0, 0, 0)); d = ImageDraw.Draw(im); y0 = 590
    d.rounded_rectangle((90, y0, W - 90, y0 + 500), 40, fill=CARD + (240,), outline=ORO, width=3)
    pts = [(2, 12), (5, 12), (7, 6), (11, 20), (15, 2), (18, 12), (22, 12)]
    d.line([(W / 2 - 33 + x * 3, y0 + 40 + y * 3) for x, y in pts], fill=ORO, width=5, joint="curve")
    d.text((W / 2, y0 + 165), "Revisas. Escuchas.", font=fuente("SG.ttf", 66, 700), fill=HUESO, anchor="mm")
    d.text((W / 2, y0 + 245), "Luego pagas.", font=fuente("SG.ttf", 66, 700), fill=ORO2, anchor="mm")
    d.rounded_rectangle((170, y0 + 305, W - 170, y0 + 400), 26, fill=HUESO)
    d.text((W / 2, y0 + 352), "Comenta ASESORÍA", font=fuente("SG.ttf", 52, 700), fill=NEG, anchor="mm")
    d.text((W / 2, y0 + 450), "o escríbenos al 0422-1609357", font=fuente("PJ.ttf", 38, 600), fill=HUESO, anchor="mm")
    im.save(dest)


def png_texto(texto, dest, y, tam=64, tipo="SG.ttf"):
    """Una caja de texto (subtítulo o frase de la voz en off) centrada en `y` píxeles, para el MP4. Nunca sale
    del área segura: se parte en líneas de hasta 760 px (650 si baja a la altura de los botones) y se sube si tocara el borde."""
    from PIL import Image, ImageDraw
    W = 1080
    im = Image.new("RGBA", (W, 1920), (0, 0, 0, 0)); d = ImageDraw.Draw(im); ft = fuente(tipo, tam, 700)
    paso = round(tam * 1.25)
    for maximo in (760, 2 * (SEGURA["botones_x"] - W // 2) - 70):  # si baja a la altura de los botones, más angosta
        lineas, linea = [], ""
        for p in texto.split():
            if d.textlength((linea + " " + p).strip(), font=ft) > maximo and linea:
                lineas.append(linea); linea = p
            else:
                linea = (linea + " " + p).strip()
        lineas.append(linea)
        ancho = max(d.textlength(l, font=ft) for l in lineas) + 64; alto = paso * len(lineas) + 36
        y0 = min(max(y - alto / 2, SEGURA["y0"]), SEGURA["y1"] - alto - 1)
        if y0 + alto <= SEGURA["botones_y"]:
            break
    d.rounded_rectangle(((W - ancho) / 2, y0, (W + ancho) / 2, y0 + alto), 26, fill=NEG + (165,))
    for i, l in enumerate(lineas):
        d.text((W / 2, y0 + 18 + paso / 2 + i * paso), l, font=ft, fill=(255, 255, 255), anchor="mm",
               stroke_width=2, stroke_fill=NEG)
    im.save(dest)
    return dest


def png_guia(dest):
    """La guía del área segura (solo para la vista previa): se ve qué taparía Instagram."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0)); d = ImageDraw.Draw(im); g = SEGURA
    for caja in ((0, 0, 1080, g["y0"]), (0, g["y1"], 1080, 1920), (g["botones_x"], g["botones_y"], 1080, g["y1"])):
        d.rectangle(caja, fill=(255, 60, 60, 70))
    d.rectangle((g["x0"], g["y0"], g["x1"], g["y1"]), outline=(95, 200, 255, 230), width=4)
    im.save(dest)
    return dest


# ---------------------------------------------------------------- 3. CapCut
def dimensiones(path):
    """Ancho y alto como se VEN (respeta la rotación del teléfono)."""
    if path.lower().endswith(FOTO_EXT):
        from PIL import Image, ImageOps
        with Image.open(path) as im:
            return ImageOps.exif_transpose(im).size
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height:stream_tags=rotate:stream_side_data=rotation", "-of", "json", path], text=True).stdout
    st = (json.loads(out or "{}").get("streams") or [{}])[0]
    w, h = st.get("width", 1080), st.get("height", 1920)
    rot = abs(int(float((st.get("tags") or {}).get("rotate", 0) or
                        next((x.get("rotation", 0) for x in st.get("side_data_list", []) if "rotation" in x), 0))))
    return (h, w) if rot % 180 == 90 else (w, h)


def encuadre(path, recortar=False):
    """Cuánto ampliar para llenar el 9:16 sin bandas negras. Si habría que recortar demasiado (video horizontal),
    devuelve None y se usa fondo desenfocado; con recortar=True (ajuste «recortar_horizontal», como los reels de
    la cámara de casco) se amplía igual y se recorta al centro."""
    try:
        w, h = dimensiones(path)
    except Exception:
        return 1.0
    fit, cover = min(1080 / w, 1920 / h), max(1080 / w, 1920 / h)
    f = cover / fit
    return round(f, 3) if f <= 1.6 or recortar else None


def armar(carpeta, nombre, cfg, log):
    """Modo clásico: un borrador desde seleccion.json (que puede venir editado a mano: se revalida con el
    análisis, para que la regla de la voz real y los cortes que respetan frases vuelvan a aplicar)."""
    sel = json.load(open(os.path.join(carpeta, "seleccion.json"), encoding="utf-8"))
    try:
        datos = json.load(open(os.path.join(carpeta, "analisis.json"), encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    if datos:
        sel = validar(sel, datos)
    return armar_sel(carpeta, sel, nombre, cfg, log)


def armar_serie(carpeta, cfg, log, cuales=None):
    """Un borrador de CapCut por cada reel de serie.json. Devuelve [(nombre, segundos)]."""
    serie = leer_serie(carpeta, cfg.get("nombre", "reel_auto_01"))
    if not serie or not serie["videos"]:
        raise RuntimeError("No hay guiones: primero pulsa «Escribir guiones».")
    hechos = []
    videos = [v for i, v in enumerate(serie["videos"]) if cuales is None or i in cuales]
    for k, sel in enumerate(videos):
        log("progreso", (k, len(videos)))
        log("estado", f"Creando {sel.get('titulo', '')} → «{sel['nombre']}» ({k + 1}/{len(videos)})")
        hechos.append((sel["nombre"], armar_sel(carpeta, sel, sel["nombre"], cfg, log)))
    log("progreso", (len(videos), len(videos)))
    return hechos


def sin_clips(sel, quitar):
    """Copia del guion sin los clips de índices `quitar`, con la narración reubicada en los clips que quedan."""
    quedan = [i for i in range(len(sel.get("clips", []))) if i not in quitar]
    mapa = {i: k for k, i in enumerate(quedan)}
    return dict(sel, clips=[sel["clips"][i] for i in quedan],
                narracion=[dict(n, clip=mapa[int(n["clip"])]) for n in sel.get("narracion", []) if int(n["clip"]) in mapa])


def fusionar_fragmentos(sel):
    """Los fragmentos de menos de 0.25 s (un corte a mano que quedó en nada: un trange de 0.05–0.1 s tumba
    pycapcut con ValueError y con todo el armado). Se fusionan con el clip ANTERIOR si es el mismo tramo
    contiguo de video; si no se pueden fusionar (tras una escena, otro archivo), se saltan y la narración
    sigue a su clip. Devuelve (sel, fusionados, saltados); no muerde el guion original."""
    clips, saltar, fusionados = list(sel.get("clips", [])), set(), 0
    for i in range(len(clips) - 1, -1, -1):
        c = clips[i]
        if i in saltar or float(c.get("segundos", 0) or 0) >= 0.25:
            continue
        if i == 0:  # sin anterior: no hay con qué fusionarlo
            saltar.add(0)
            continue
        a = clips[i - 1]
        contiguo = (a.get("archivo") == c.get("archivo") and not a.get("foto") and not c.get("foto")
                    and not es_escena(a) and not es_escena(c)
                    and abs(float(a.get("desde", 0)) + float(a.get("segundos", 0)) - float(c.get("desde", 0))) < 0.05)
        if not contiguo or i - 1 in saltar:
            saltar.add(i)
            continue
        a = dict(a, segundos=round(float(a.get("segundos", 0)) + float(c.get("segundos", 0) or 0), 3))
        clips[i - 1] = a
        saltar.add(i)  # el fragmento quedó fundido dentro del anterior: sobra como clip
        fusionados += 1
    sel = dict(sel, clips=clips)
    if saltar:
        sel = sin_clips(sel, saltar)  # la lista completa: sin_clips reubica la narración con los índices de antes
    return sel, fusionados, len(saltar) - fusionados


def renderizar_escenas(carpeta, sel, nombre, log):
    """Renderiza las escenas del guion a <carpeta>/_reel_studio/escenas/ y anota la ruta en el clip ("mp4").
    Una escena que falla se omite con aviso (la narración se reubica) y el reel se arma igual.
    Si el .mp4 salió algo más corto que lo pedido, el clip se acorta a lo que dura de verdad (pycapcut rechaza un
    tramo que pase del final del archivo)."""
    idx = [i for i, c in enumerate(sel.get("clips", [])) if es_escena(c)]
    if not idx:
        return sel
    cache = os.path.join(carpeta, "_reel_studio", "escenas")
    os.makedirs(cache, exist_ok=True)
    clips, fallidas = list(sel["clips"]), set()
    for k, i in enumerate(idx):
        c = clips[i]
        log("estado", f"«{nombre}»: renderizando escena {k + 1}/{len(idx)} ({c['escena']})…")
        try:
            mp4 = escenas.render(c["escena"], c["datos"], cache, dur=c["segundos"], log=log)
            seg = c["segundos"]
            try:
                real = duracion(mp4)
            except (OSError, ValueError):
                real = None  # sin ffprobe no se mide; pycapcut lo comprobará al armar
            if real is not None:
                if real < 0.5:
                    raise RuntimeError(f"el video de la escena dura {real:.2f} s")
                seg = min(seg, int((real - 0.01) * 100) / 100)
            clips[i] = dict(c, mp4=mp4, segundos=seg)
        except Exception as e:
            fallidas.add(i)
            log("error", f"«{nombre}»: la escena «{c['escena']}» falló y se omite: {e}")
    return sin_clips(dict(sel, clips=clips), fallidas)


# Altura del texto de la narración (CapCut: transform_y -1 = abajo … 1 = arriba, centro de la caja de texto;
# y en píxeles = 960 - transform_y * 960). Sobre una escena: y ≈ 1670, en la franja libre y dentro de la zona segura.
Y_VOZ = -0.42
Y_VOZ_ESCENA = -0.74


# Dónde van los subtítulos de la voz real: «medio» (algo bajo el centro: se leen sin tapar la cara) o «abajo»
# (la altura de siempre, la de la voz en off).
Y_SUBS = {"medio": -0.104, "abajo": Y_VOZ}
# Mientras está la tarjeta del CTA (590-1090 px), el subtítulo del medio baja justo debajo de ella: no se pisan.
Y_SUB_CON_CTA = -0.29


def y_px(transform_y):
    """De la altura de CapCut (-1 abajo … 1 arriba) a píxeles del cuadro 1080x1920."""
    return round(960 - transform_y * 960)


def carpeta_reel(carpeta, nombre):
    out = os.path.join(carpeta, "_reel_studio", re.sub(r"[^\w\-]+", "_", nombre))
    os.makedirs(out, exist_ok=True)
    return out


def preparar_sel(carpeta, sel, nombre, log):
    """Lo que TODA salida (CapCut o MP4) hace antes de armar: fusiona fragmentos ínfimos, vuelve a aplicar la
    regla de la voz real (el guion puede venir editado a mano) y renderiza las escenas animadas."""
    sel, fusionados, saltados = fusionar_fragmentos(sel)
    if fusionados or saltados:
        log("error", f"«{nombre}»: {fusionados} fragmento(s) de menos de 0.25 s se fusionaron con el clip "
                     f"anterior y {saltados} se saltaron (tumbaban el armado).")
    try:  # re-verificación defensiva: seleccion.json/serie.json pueden venir editados a mano
        datos = json.load(open(os.path.join(carpeta, "analisis.json"), encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    sel = marcar_habla_sel(sel, datos)
    return renderizar_escenas(carpeta, sel, nombre, log)


def tts_de(cfg, log):
    """La función que genera la voz en off (texto, carpeta) -> WAV o None, o None si está apagada en los ajustes.
    Si falla (sin internet, sin edge-tts) avisa UNA vez y el reel sigue sin esa voz."""
    if not cfg.get("voz_tts"):
        return None
    import voz_tts
    voz, avisado = cfg.get("voz_nombre") or voz_tts.VOZ, []

    def tts(texto, carpeta):
        wav = voz_tts.sintetizar(texto, carpeta, voz)
        if wav is None and not avisado:
            avisado.append(1)
            log("error", "No pude generar la voz en off (¿sin internet o falta instalar edge-tts?). "
                         "El reel sigue; en CapCut puedes aplicar Texto a voz a la pista «voz».")
        return wav
    return tts


MAX_SILENCIO = 0.45      # la pausa que se quita (el umbral del corte a mano que ya habíamos validado: reel14)
MARGEN_SILENCIO = 0.08   # colchón que queda a cada lado del corte
ZOOM_SALTO = 1.12        # cada corte alterna el zoom para que el salto se lea como cambio de plano


def segmentos_con_ritmo(habla, segundos, max_silencio=MAX_SILENCIO, margen=MARGEN_SILENCIO):
    """Tramos del clip sin pausas muertas: una pausa > max_silencio entre dos frases dice algo y se recorta
    dejando `margen` a cada lado (de paso se quita el silencio suelto del borde). Devuelve [(a, b)] relativos
    al clip, o [] si no hay nada que quitar (sin habla o ninguna pausa pasa el umbral). Con los tiempos de
    Whisper solo se corta ENTRE frases con texto, nunca dentro de una."""
    spans = []
    for h in sorted((habla or []), key=lambda x: x["ini"]):
        if not (h.get("texto") or "").strip() or h["fin"] - h["ini"] < 0.15:
            continue
        if spans and h["ini"] - spans[-1][1] <= 0.12:  # frase pegada a frase: la pausa corta es parte del habla
            spans[-1] = (spans[-1][0], max(spans[-1][1], h["fin"]))
        else:
            spans.append((h["ini"], h["fin"]))
    if not spans:
        return []
    segs, a = [], max(0.0, spans[0][0] - margen)
    for i in range(len(spans) - 1):
        if spans[i + 1][0] - spans[i][1] > max_silencio:
            segs.append((a, min(spans[i][1] + margen, segundos)))
            a = max(0.0, spans[i + 1][0] - margen)
    segs.append((a, min(spans[-1][1] + margen, segundos)))
    return [(round(x, 3), round(y, 3)) for x, y in segs if min(x, y) < y and y - x >= 0.3]


def linea_tiempo(carpeta, sel, nombre, cfg, tts=None):
    """La línea de tiempo del reel, neutra: no sabe de CapCut ni de ffmpeg. La consumen los dos exportadores
    (armar_sel -> borrador de CapCut; exportar_mp4 -> video final), así que lo que se ve y se oye es lo mismo
    en ambos. Genera los PNG de marca y, si se pasa `tts`, el audio de cada frase de la voz en off.
    Devuelve {"nombre", "out", "total", "clips", "overlays", "narracion", "subtitulos", "cues", "drop", "cta_ini"}."""
    fmt = FORMATOS.get(sel.get("formato"), FORMATOS["asi_compras"])
    out = carpeta_reel(carpeta, nombre)
    voz = cfg.get("voz_en_off", True)
    narrados = {int(n["clip"]) for n in sel.get("narracion", [])}
    clips, inicio, t = [], [], 0.0
    origen, tramos_de = [], {}  # índices del plan que salieron de cada clip del guion, y su tramo dentro del original
    for i_clip, c in enumerate(sel["clips"]):
        if es_escena(c):  # escena animada ya renderizada: pantalla completa, sin sonido, sin encuadre ni desenfoque
            clips.append({"tipo": "escena", "path": c["mp4"], "inicio": t, "segundos": c["segundos"],
                          "desde": 0.0, "vol": 0.0, "escala": 1.0, "material": c.get("material")})
            inicio.append(t); t += c["segundos"]; origen.append([len(clips) - 1])
            continue
        path = os.path.join(carpeta, c["archivo"])
        if c["foto"]:
            path = foto_compatible(path)
        # llenar el 9:16: nada de bandas negras (None = horizontal: fondo desenfocado)
        esc = encuadre(path, bool(cfg.get("recortar_horizontal")))
        if c["foto"]:  # zoom lento: nada de fotos quietas
            clips.append({"tipo": "foto", "path": path, "inicio": t, "segundos": c["segundos"], "desde": 0.0,
                          "vol": 0.0, "escala": esc})
        else:
            # voz en off: el sonido original solo queda donde alguien dice algo clave (clip marcado «audio»)
            vol = cfg["vol_clips"] if (c.get("audio") or not voz or i_clip not in narrados) else 0.0
            # RITMO: quitar las pausas muertas del habla (recorte del pipeline a mano: pausa > 0.45 s fuera,
            # zoom alternado para que el salto se lea como cambio de plano). Un clip sin cortes queda igual.
            pedazos = segmentos_con_ritmo(c.get("habla", []), c["segundos"]) if cfg.get("ritmo", True) else []
            if sum(b - a for a, b in pedazos) > c["segundos"] - 0.3 and len(pedazos) < 2:  # casi sin ahorro: intacto
                pedazos = []
            tramos = pedazos or [(0.0, c["segundos"])]
            tramos_de[i_clip] = tramos
            for j, (a, b) in enumerate(tramos):
                clips.append({"tipo": "video", "path": path, "inicio": t, "segundos": round(b - a, 3),
                              "desde": round(c["desde"] + a, 3), "vol": vol, "escala": esc,
                              "paso": c.get("paso"),
                              "zoom": (ZOOM_SALTO if (esc is not None and j % 2) else None)})
                inicio.append(t); t += b - a
            origen.append([len(clips) - n for n in range(len(tramos), 0, -1)])
    overlays = []

    def overlay(png, start, dur, pista="textos"):
        overlays.append({"png": png, "inicio": start, "dur": dur, "pista": pista})

    # Gancho (primer clip), chip de cada paso (primer clip del paso) y CTA (último tramo de video real)
    fin_gancho = 0.0
    if origen and not es_escena(sel["clips"][0]):
        png_gancho(sel["gancho"], sel.get("promesa", ""), g := os.path.join(out, "gancho.png"))
        # La tarjeta del gancho es la portada: se lee mínimo 2,5 s aunque el primer clip sea más corto (había un
        # gancho de 1,1 s y la tarjeta desaparecía antes de poder leerla).
        fin_gancho = min(t, max(2.5, clips[origen[0][0]]["segundos"]))
        overlay(g, 0, min(4.0, fin_gancho), "gancho")
    cues, paso_visto = [], set()
    for i, c in enumerate(sel["clips"]):
        p = c.get("paso", "")
        if p in fmt["pasos"] and p not in paso_visto and i > 0:
            paso_visto.add(p)  # una escena que abre el paso lo consume: no hay chip, ni tarde en otro clip
            k = origen[i][0]
            if not es_escena(c):
                num = p if sel.get("formato") == "asi_compras" else str(len(paso_visto))
                titulo = re.sub(r"^Dato \d+$", f"Dato {num}", fmt["pasos"][p])
                if inicio[k] >= fin_gancho - 0.2:  # dos tarjetas encima no: si aún está el gancho, ese chip no sale
                    png_paso(num, titulo, png := os.path.join(out, f"paso{p}.png"), fmt["kicker"])
                    overlay(png, inicio[k], min(3.5, clips[k]["segundos"]))
            cues.append(inicio[k])
    # CTA: nunca encima de una escena (taparía su texto). Si el reel cierra con la escena «cta», ella ya es el cierre;
    # si cierra con otra escena, la tarjeta va al final del último clip de video real (si no hay, no va).
    ult = sel["clips"][-1]
    cta_ini = t - min(ult["segundos"], 4.0)
    if not es_escena(ult):
        i_sel = len(sel["clips"]) - 1
    elif ult["escena"] == "cta":
        i_sel = None  # la escena ya es el cierre: la tarjeta no va
    else:
        i_sel = next((i for i in range(len(sel["clips"]) - 1, -1, -1) if not es_escena(sel["clips"][i])), None)
    if i_sel is not None:
        k = origen[i_sel][-1]  # el último tramo: el ritmo pudo haber partido el clip
        fin = inicio[k] + clips[k]["segundos"]
        cta_ini = fin - min(clips[k]["segundos"], 4.0)
        png_cta(cta := os.path.join(out, "cta.png"))
        overlay(cta, cta_ini, fin - cta_ini, "cta")

    tramos_escena = [(inicio[origen[i][0]], inicio[origen[i][0]] + c["segundos"])
                     for i, c in enumerate(sel["clips"]) if es_escena(c)]
    # Subtítulos automáticos de la voz real: en los clips que suenan (sin voz en off encima) se escribe lo que la
    # persona dice, en trozos cortos y grandes. Se omiten donde ya hay narración para no poner dos textos a la vez.
    y_sub = Y_SUBS.get(cfg.get("subs_pos"), Y_VOZ)
    subt = []
    for i, c in enumerate(sel["clips"]):
        if es_escena(c) or c.get("foto") or (voz and i in narrados):
            continue
        for a, dur, texto in subtitulos(c.get("habla", [])):
            if a >= c["segundos"]:
                continue
            # el ritmo pudo partir el clip: cada subtítulo cae dentro de su tramo (no cruza cortes: nace de una frase)
            for k, (pa, pb) in zip(origen[i], tramos_de[i]):
                p, f2 = max(pa, a), min(pb, a + dur)
                if f2 - p > 0.12:
                    subt.append((inicio[k] + (p - pa), f2 - p, texto))

    # Narración (voz en off). Sobre video real va donde siempre; si toca una escena o chocaría con un subtítulo,
    # baja a la franja libre de abajo. El TEXTO nunca se sale de su clip (cortaría encima del texto de otro);
    # el AUDIO suena entero y la frase siguiente espera a que termine.
    narr, fin_ocupado = [], 0.0
    for n in sel.get("narracion", []):
        k = origen[int(n["clip"])][0]  # los clips narrados no llevan habla (regla de la voz real): no se parten
        base = inicio[k]
        fin_clip = base + clips[k]["segundos"]
        start = max(base + float(n.get("en", 0.3)), fin_ocupado)
        dur = max(1.5, len(n["texto"].split()) * 0.38)  # ~2,6 palabras por segundo
        dur = min(dur, fin_clip - start)
        if dur <= 0 or start + dur > t:
            continue
        wav = tts(n["texto"], os.path.join(out, "voz")) if tts else None
        try:
            dur_voz = duracion(wav) if wav else 0.0
        except (OSError, ValueError):
            wav, dur_voz = None, 0.0
        sobre_escena = any(a < start + dur and start < b for a, b in tramos_escena)
        choca = y_sub == Y_VOZ and any(a < start + dur and start < a + b for a, b, _ in subt)  # subt: (inicio, duración)
        narr.append({"texto": n["texto"], "inicio": start, "dur": dur, "sobre_escena": sobre_escena,
                     "y": Y_VOZ_ESCENA if (sobre_escena or choca) else Y_VOZ, "wav": wav, "dur_voz": dur_voz})
        fin_ocupado = start + max(dur, dur_voz) + 0.1

    drop = next((inicio[origen[i][0]] for i, c in enumerate(sel["clips"]) if c.get("paso") == "3"), t / 3)
    return {"nombre": nombre, "out": out, "total": t, "clips": clips, "overlays": overlays, "narracion": narr,
            "subtitulos": [{"inicio": s, "dur": d, "texto": x,
                            "y": Y_SUB_CON_CTA if y_sub > Y_SUB_CON_CTA and any(
                                o["pista"] == "cta" and o["inicio"] < s + d and s < o["inicio"] + o["dur"]
                                for o in overlays) else y_sub} for s, d, x in subt],
            "cues": cues, "drop": drop, "cta_ini": cta_ini}


def armar_sel(carpeta, sel, nombre, cfg, log):
    """Exportador a CapCut: escribe la línea de tiempo como un borrador que CapCut abre como propio."""
    import pycapcut as cc
    from pycapcut import trange_seconds, tim

    sel = preparar_sel(carpeta, sel, nombre, log)
    # Cada escena se prueba con pycapcut antes de crear el borrador: si su tramo no cabe en el .mp4 (ValueError) u
    # otro fallo del archivo, se omite como una escena fallida (narración reubicada) en vez de tumbar todo el reel.
    clips, malas = list(sel.get("clips", [])), set()
    for i, c in enumerate(clips):
        if es_escena(c):
            try:
                mat = cc.VideoMaterial(c["mp4"])
                cc.VideoSegment(mat, trange_seconds(0, duration=c["segundos"]), volume=0)
                clips[i] = dict(c, material=mat)
            except Exception as e:
                malas.add(i)
                log("error", f"«{nombre}»: la escena «{c['escena']}» no se pudo poner en CapCut y se omite: {e}")
    sel = sin_clips(dict(sel, clips=clips), malas)
    if not sel.get("clips"):
        raise RuntimeError(f"«{nombre}» no tiene clips.")
    plan = linea_tiempo(carpeta, sel, nombre, cfg, tts_de(cfg, log))
    t = plan["total"]
    script = cc.DraftFolder(cfg["drafts"]).create_draft(nombre, 1080, 1920, allow_replace=True)
    script.add_track(cc.TrackType.video).add_track(cc.TrackType.video, "textos", relative_index=1)
    script.add_track(cc.TrackType.video, "cta", relative_index=2)
    script.add_track(cc.TrackType.text, "voz")
    script.add_track(cc.TrackType.text, "subtitulos")

    for c in plan["clips"]:
        tr = trange_seconds(c["inicio"], duration=c["segundos"])
        if c["tipo"] == "escena":
            script.add_segment(cc.VideoSegment(c["material"], tr, volume=0), "video")
            continue
        esc = c["escala"]
        if c["tipo"] == "foto":
            seg = cc.VideoSegment(c["path"], tr)
            base = esc or 1.0
            seg.add_keyframe(cc.KeyframeProperty.uniform_scale, tim(0), base)
            seg.add_keyframe(cc.KeyframeProperty.uniform_scale, tim(f"{c['segundos']}s"), round(base * 1.15, 3))
        else:
            z = c.get("zoom") or 1.0  # el zoom del jump cut también en CapCut: el borrador queda como el MP4
            sc = (esc or 1.0) * z if esc is not None else None
            seg = cc.VideoSegment(c["path"], tr, volume=c["vol"],
                                  source_timerange=trange_seconds(c["desde"], duration=c["segundos"]),
                                  clip_settings=cc.ClipSettings(scale_x=sc, scale_y=sc) if sc and sc != 1.0 else None)
        if esc is None:
            seg.add_background_filling("blur", 0.375)
        script.add_segment(seg, "video")

    for o in plan["overlays"]:
        seg = cc.VideoSegment(o["png"], trange_seconds(o["inicio"], duration=o["dur"]))
        f = min(0.3, o["dur"] / 4)
        # lo que abre el reel entra ya visible: el primer cuadro es la portada en Instagram
        for x, a in ((0, 1.0 if o["inicio"] < 0.01 else 0.0), (f, 1.0), (o["dur"] - f, 1.0), (o["dur"], 0.0)):
            seg.add_keyframe(cc.KeyframeProperty.alpha, tim(f"{x}s"), a)
        script.add_segment(seg, "cta" if o["pista"] == "cta" else "textos")

    # Narración como texto en la pista «voz». Si la voz en off ya se generó (ajuste «voz_tts»), su audio va en la
    # pista «voz_audio» y el texto queda de subtítulo; si no, en CapCut: seleccionar esos textos -> Texto a voz.
    estilo = cc.TextStyle(size=7, bold=True, color=(0.94, 0.93, 0.91), align=1, auto_wrapping=True)
    estilo_sub = cc.TextStyle(size=10, bold=True, color=(1, 1, 1), align=1, auto_wrapping=True)
    for n in plan["narracion"]:
        script.add_segment(cc.TextSegment(n["texto"], trange_seconds(n["inicio"], duration=n["dur"]), style=estilo,
                                          background=cc.TextBackground(color="#090807", alpha=0.6, round_radius=0.3),
                                          clip_settings=cc.ClipSettings(transform_y=n["y"])), "voz")
    for s in plan["subtitulos"]:
        script.add_segment(cc.TextSegment(s["texto"], trange_seconds(s["inicio"], duration=s["dur"]), style=estilo_sub,
                                          background=cc.TextBackground(color="#090807", alpha=0.55, round_radius=0.3),
                                          clip_settings=cc.ClipSettings(transform_y=s["y"])), "subtitulos")
    con_voz = [n for n in plan["narracion"] if n["wav"] and min(n["dur_voz"] - 0.01, t - n["inicio"]) > 0.1]
    if con_voz:
        script.add_track(cc.TrackType.audio, "voz_audio")
        for n in con_voz:
            script.add_segment(cc.AudioSegment(n["wav"], trange_seconds(
                n["inicio"], duration=min(n["dur_voz"] - 0.01, t - n["inicio"]))), "voz_audio")

    if cfg["musica"]:
        try:
            from gen_music import music  # está en la carpeta reel-capcut
            music(t, plan["cues"], plan["drop"], plan["cta_ini"], mus := os.path.join(plan["out"], f"musica_{nombre}.wav"))
            script.add_track(cc.TrackType.audio, "musica")
            script.add_segment(cc.AudioSegment(mus, trange_seconds(0, duration=min(t, duracion(mus) - 0.01)),
                                               volume=cfg["vol_musica"]), "musica")
        except ImportError:
            log("error", "No encontré gen_music.py junto al programa: el borrador va sin música.")
    script.save()
    return t


# ---------------------------------------------------------------- 3b. MP4 final (sin pasar por CapCut)
CARPETA_LISTOS = "Reels listos"


def ganchos_de(sel):
    """Ganchos de prueba del reel (A/B/C/D): los que escribió el dueño en el guion, sin vacíos ni repetidos y
    sin el gancho principal. Cada uno sale como un MP4 aparte que solo cambia el primer texto."""
    vistos, out = {(sel.get("gancho") or "").strip().lower()}, []
    for g in sel.get("ganchos") or []:
        g = str(g).strip()
        if g and g.lower() not in vistos:
            vistos.add(g.lower())
            out.append(g)
    return out[:5]


def exportar_mp4(carpeta, sel, nombre, cfg, log, previa=False):
    """Exportador a MP4: el reel terminado (1080x1920, 30 fps, master a -14 LUFS) en «Reels listos/», con su
    copy en un .txt al lado y un MP4 más por cada gancho de prueba. Con previa=True hace un borrador rápido a
    media resolución con la guía del área segura, para revisar antes de exportar.
    Devuelve [{"archivo", "segundos", "medidas", "avisos"}], el principal primero."""
    import render_mp4
    sel = preparar_sel(carpeta, sel, nombre, log)
    if not sel.get("clips"):
        raise RuntimeError(f"«{nombre}» no tiene clips.")
    plan = linea_tiempo(carpeta, sel, nombre, cfg, tts_de(cfg, log))
    limpio = re.sub(r"[^\w\-]+", "_", nombre)
    if previa:
        destino = os.path.join(plan["out"], "previa.mp4")
        return [render_mp4.exportar(plan, destino, cfg, log, previa=True, guia=png_guia(os.path.join(plan["out"], "guia.png")))]
    listos = os.path.join(carpeta, CARPETA_LISTOS)
    os.makedirs(listos, exist_ok=True)
    hechos = [render_mp4.exportar(plan, os.path.join(listos, limpio + ".mp4"), cfg, log)]
    hay_gancho = any(o["pista"] == "gancho" for o in plan["overlays"])
    for k, g in enumerate(ganchos_de(sel) if hay_gancho else []):
        letra = "BCDEF"[k]
        log("estado", f"«{nombre}»: gancho {letra} · {g}")
        png_gancho(g, sel.get("promesa", ""), png := os.path.join(plan["out"], f"gancho_{letra}.png"))
        variante = dict(plan, overlays=[dict(o, png=png) if o["pista"] == "gancho" else o for o in plan["overlays"]])
        hechos.append(dict(render_mp4.exportar(variante, os.path.join(listos, f"{limpio}_gancho-{letra}.mp4"), cfg, log,
                                               reusar=True), gancho=g))
    import copys  # el copy va siempre al lado del MP4: el que editó el dueño o, si no hay, el de reglas
    with open(os.path.join(listos, limpio + ".txt"), "w", encoding="utf-8") as f:
        f.write(copys.en_texto(sel.get("copy") or copys.generar(sel, cfg.get("catalogo")),
                               ganchos_de(sel) if hay_gancho else []))
    return hechos


def exportar_serie(carpeta, cfg, log, cuales=None, previa=False):
    """Un MP4 por cada reel de serie.json (o solo los índices `cuales`). Devuelve la lista de exportar_mp4."""
    serie = leer_serie(carpeta, cfg.get("nombre", "reel_auto_01"))
    if not serie or not serie["videos"]:
        raise RuntimeError("No hay guiones: primero pulsa «Escribir guiones».")
    hechos = []
    videos = [v for i, v in enumerate(serie["videos"]) if cuales is None or i in cuales]
    for k, sel in enumerate(videos):
        log("progreso", (k, len(videos)))
        log("estado", f"Exportando {sel.get('titulo', '')} → «{sel['nombre']}» ({k + 1}/{len(videos)})")
        hechos += exportar_mp4(carpeta, sel, sel["nombre"], cfg, log, previa=previa)
    log("progreso", (len(videos), len(videos)))
    return hechos


# ---------------------------------------------------------------- interfaz
def interfaz():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    root = tk.Tk(); root.title("Reel Studio · DropAudio CCS"); root.geometry("1280x800"); root.configure(bg="#0C0B09")
    st = ttk.Style(); st.theme_use("clam")
    for w in ("TFrame", "TLabel", "TCheckbutton"):
        st.configure(w, background="#0C0B09", foreground="#F0EDE8")
    st.configure("TButton", background="#CDA860", foreground="#090807", font=("Segoe UI", 10, "bold"), padding=6)
    st.map("TButton", background=[("active", "#E2BE72"), ("disabled", "#5a4d33")])
    st.configure("Treeview", background="#15130f", fieldbackground="#15130f", foreground="#F0EDE8", rowheight=24)
    st.configure("Treeview.Heading", background="#967337", foreground="#090807", font=("Segoe UI", 9, "bold"))
    st.configure("TNotebook", background="#0C0B09"); st.configure("TNotebook.Tab", padding=(14, 6))

    cola = queue.Queue()
    v = {k: tk.StringVar(value=x) for k, x in {
        "carpeta": os.path.join(rutas.datos(), "Videos Dropaudioccs"), "vision": "gemma3:4b", "jev": "nimble:latest",
        "escritor": "glm-5.3:cloud", "whisper": "small", "nombre": "reel_auto_01", "drafts": CAPCUT_DRAFTS,
        "estado": "Elige una carpeta y pulsa Analizar."}.items()}
    paso, minimo = tk.DoubleVar(value=3.0), tk.DoubleVar(value=0.5)
    vol_clips, vol_musica = tk.DoubleVar(value=1.0), tk.DoubleVar(value=0.25)
    rehacer, con_musica = tk.BooleanVar(value=False), tk.BooleanVar(value=True)

    # --- barra superior
    top = ttk.Frame(root, padding=10); top.pack(fill="x")
    ttk.Label(top, text="Carpeta").grid(row=0, column=0, sticky="w")
    ttk.Entry(top, textvariable=v["carpeta"], width=70).grid(row=0, column=1, columnspan=4, sticky="we", padx=6)
    ttk.Button(top, text="Elegir…", command=lambda: v["carpeta"].set(filedialog.askdirectory() or v["carpeta"].get())
               ).grid(row=0, column=5, sticky="w")
    combos = {}
    for i, (k, txt) in enumerate((("vision", "Visión"), ("jev", "Decisión (Jev)"), ("escritor", "Guion"), ("whisper", "Whisper"))):
        ttk.Label(top, text=txt).grid(row=1, column=i * 2 % 6, sticky="w", pady=(8, 0)) if i < 3 else \
            ttk.Label(top, text=txt).grid(row=2, column=0, sticky="w", pady=(8, 0))
        cb = ttk.Combobox(top, textvariable=v[k], width=24)
        cb.grid(row=1 if i < 3 else 2, column=(i * 2 + 1) % 6 if i < 3 else 1, sticky="w", padx=6, pady=(8, 0))
        combos[k] = cb
    combos["whisper"]["values"] = ["(ninguno)", "tiny", "base", "small", "medium"]
    ttk.Label(top, text="Seg. entre fotogramas").grid(row=2, column=2, sticky="w", pady=(8, 0))
    ttk.Spinbox(top, from_=1, to=10, increment=0.5, textvariable=paso, width=6).grid(row=2, column=3, sticky="w", padx=6)
    ttk.Checkbutton(top, text="Rehacer análisis", variable=rehacer).grid(row=2, column=4, sticky="w")
    ttk.Button(top, text="↻ Modelos", command=lambda: hilo(cargar_modelos, silencioso=True)).grid(row=2, column=5, sticky="w")
    ttk.Label(top, text="Borradores CapCut").grid(row=3, column=0, sticky="w", pady=(8, 0))
    ttk.Entry(top, textvariable=v["drafts"], width=70).grid(row=3, column=1, columnspan=4, sticky="we", padx=6, pady=(8, 0))

    # --- botones de pasos
    bar = ttk.Frame(root, padding=(10, 0)); bar.pack(fill="x")
    b1 = ttk.Button(bar, text="1 · Analizar", command=lambda: hilo(t_analizar))
    b2 = ttk.Button(bar, text="2 · Escribir guion", command=lambda: hilo(t_guion))
    b3 = ttk.Button(bar, text="3 · Crear en CapCut", command=lambda: hilo(t_armar))
    for b in (b1, b2, b3):
        b.pack(side="left", padx=(0, 8))
    ttk.Label(bar, text="  Nombre").pack(side="left"); ttk.Entry(bar, textvariable=v["nombre"], width=18).pack(side="left", padx=4)
    ttk.Label(bar, text=" Vol. clips").pack(side="left"); ttk.Spinbox(bar, from_=0, to=1, increment=0.1, textvariable=vol_clips, width=4).pack(side="left")
    ttk.Label(bar, text=" Mín. usable").pack(side="left"); ttk.Spinbox(bar, from_=0, to=1, increment=0.05, textvariable=minimo, width=5).pack(side="left")
    ttk.Checkbutton(bar, text="Música", variable=con_musica).pack(side="left", padx=(8, 0))
    ttk.Spinbox(bar, from_=0, to=1, increment=0.05, textvariable=vol_musica, width=5).pack(side="left")
    barra = ttk.Progressbar(bar, mode="indeterminate", length=180); barra.pack(side="right")

    # --- pestañas
    nb = ttk.Notebook(root); nb.pack(fill="both", expand=True, padx=10, pady=8)
    f1, f2, f3 = ttk.Frame(nb), ttk.Frame(nb), ttk.Frame(nb)
    nb.add(f1, text="Decisiones por toma"); nb.add(f2, text="Guion (editable)"); nb.add(f3, text="Registro")
    cols = ("archivo", "tiempo", "tipo", "usable", "interes", "habla", "descripcion")
    tv = ttk.Treeview(f1, columns=cols, show="headings")
    for c, w in zip(cols, (210, 80, 130, 65, 65, 260, 460)):
        tv.heading(c, text=c.capitalize()); tv.column(c, width=w, anchor="w")
    tv.tag_configure("buena", foreground="#E2BE72"); tv.tag_configure("mala", foreground="#7a7368")
    sb = ttk.Scrollbar(f1, command=tv.yview); tv.configure(yscrollcommand=sb.set)
    tv.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
    guion = tk.Text(f2, bg="#15130f", fg="#F0EDE8", insertbackground="#CDA860", font=("Consolas", 10), wrap="word")
    guion.pack(fill="both", expand=True)
    ttk.Button(f2, text="Guardar cambios del guion", command=lambda: guardar_guion()).pack(anchor="e", pady=4)
    reg = tk.Text(f3, bg="#15130f", fg="#F0EDE8", font=("Consolas", 9)); reg.pack(fill="both", expand=True)
    ttk.Label(root, textvariable=v["estado"], padding=(10, 0, 10, 8), font=("Segoe UI", 10, "bold")).pack(fill="x")

    # --- lógica
    def log(tipo, x):
        cola.put((tipo, x))

    def cfg():
        return {"vision": v["vision"].get(), "jev": v["jev"].get(), "escritor": v["escritor"].get(),
                "whisper": v["whisper"].get(), "paso": float(paso.get()), "minimo": float(minimo.get()),
                "drafts": v["drafts"].get(), "vol_clips": float(vol_clips.get()), "vol_musica": float(vol_musica.get()),
                "musica": con_musica.get()}

    def hilo(fn, silencioso=False):
        for b in (b1, b2, b3):
            b.state(["disabled"])
        barra.start(12)

        def correr():
            t0 = time.time()
            try:
                msg = fn()
                log("silencio" if silencioso else "listo", f"{msg}  ({time.time() - t0:.0f} s)")
            except Exception as e:
                log("fallo", str(e))
        threading.Thread(target=correr, daemon=True).start()

    def cargar_modelos():
        ms = modelos()
        log("modelos", ms)
        return f"{len(ms)} modelos de Ollama cargados"

    def t_analizar():
        log("limpiar", None)
        datos = analizar(v["carpeta"].get(), cfg(), log, rehacer.get())
        tomas = sum(len(d["tomas"]) for d in datos.values())
        return f"✅ Análisis listo: {len(datos)} archivos, {tomas} tomas. Ahora pulsa 2 · Escribir guion."

    def t_guion():
        sel = hacer_guion(v["carpeta"].get(), cfg(), log)
        log("guion", sel)
        dur = sum(c["segundos"] for c in sel["clips"])
        return f"✅ Guion listo: {len(sel['clips'])} clips, {dur:.1f} s. Revísalo en la pestaña Guion y pulsa 3."

    def t_armar():
        t = armar(v["carpeta"].get(), v["nombre"].get(), cfg(), log)
        return (f"✅ Borrador '{v['nombre'].get()}' ({t:.1f} s) creado en CapCut. Ábrelo, selecciona los textos de la "
                f"pista 'voz' → Texto a voz → Nandez.")

    def guardar_guion():
        try:
            sel = json.loads(guion.get("1.0", "end"))
            json.dump(sel, open(os.path.join(v["carpeta"].get(), "seleccion.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            v["estado"].set("Guion guardado. Pulsa 3 · Crear en CapCut.")
        except Exception as e:
            messagebox.showerror("Guion", f"El JSON tiene un error: {e}")

    def bombear():
        while not cola.empty():
            tipo, x = cola.get()
            if tipo == "estado":
                v["estado"].set(x)
            elif tipo == "fila":
                habla = " ".join(h["texto"] for h in x["habla"])[:120]
                for t in x["tomas"]:
                    tag = "buena" if t["usable"] >= minimo.get() else "mala"
                    tv.insert("", "end", tags=(tag,), values=(x["archivo"], f"{t['inicio']}s", t["tipo"], t["usable"],
                                                              t["interes"], habla, t["descripcion"]))
                tv.yview_moveto(1)
            elif tipo == "limpiar":
                tv.delete(*tv.get_children())
            elif tipo == "guion":
                guion.delete("1.0", "end"); guion.insert("1.0", json.dumps(x, ensure_ascii=False, indent=1)); nb.select(f2)
            elif tipo == "modelos":
                todos = [n for n, _ in x]; vision = [n for n, vis in x if vis] or todos
                combos["vision"]["values"] = vision; combos["jev"]["values"] = todos
                combos["escritor"]["values"] = ["(reglas, sin IA)"] + todos
            if tipo in ("error", "fallo", "listo", "estado"):
                reg.insert("end", f"[{time.strftime('%H:%M:%S')}] {x}\n"); reg.see("end")
            if tipo == "silencio":
                barra.stop(); v["estado"].set(x)
                for b in (b1, b2, b3):
                    b.state(["!disabled"])
            if tipo in ("listo", "fallo"):
                barra.stop()
                for b in (b1, b2, b3):
                    b.state(["!disabled"])
                v["estado"].set(x if tipo == "listo" else f"❌ {x}")
                root.bell()
                (messagebox.showinfo if tipo == "listo" else messagebox.showerror)("Reel Studio", x)
        root.after(150, bombear)

    # si ya hay análisis o guion en la carpeta, mostrarlos
    def cargar_previos():
        c = v["carpeta"].get()
        if os.path.exists(os.path.join(c, "analisis.json")):
            for d in json.load(open(os.path.join(c, "analisis.json"), encoding="utf-8")).values():
                log("fila", d)
        if os.path.exists(os.path.join(c, "seleccion.json")):
            log("guion", json.load(open(os.path.join(c, "seleccion.json"), encoding="utf-8")))
    v["carpeta"].trace_add("write", lambda *a: (log("limpiar", None), cargar_previos()))

    cargar_previos(); bombear(); hilo(cargar_modelos, silencioso=True)
    root.mainloop()


if __name__ == "__main__":
    interfaz()
