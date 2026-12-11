"""
Reel Studio (versión web local) · DropAudio CCS
Abre una interfaz en tu navegador (http://127.0.0.1:8765) que usa el mismo motor de reel_studio.py.
Solo escucha en tu PC (127.0.0.1): nadie más en la red puede abrirla.

Ejecutar:  python studio_web.py      (o doble clic en Reel_Studio.bat)
"""
import copys
import json, os, subprocess, sys, threading, time, traceback, webbrowser, hashlib, tempfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import reel_studio as core
import escenas
import actualizador
import rutas
import ollama_catalogo
import version
import ganchos
import resultados

PUERTO = 8765
# BASE: donde viven tus datos (config, log, fuentes). RES: archivos de la app (html). En el .exe BASE (%APPDATA%\ReelStudio) y
# RES (el paquete) son carpetas distintas; en desarrollo son la misma carpeta del script.
BASE = rutas.datos()
RES = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
AQUI = BASE
rutas.migrar_datos()
CFG_FILE = os.path.join(BASE, "studio_config.json")

CFG = {"carpeta": rutas.videos_defecto(), "vision": "gemma3:4b", "jev": "nimble:latest",
       "escritor": "glm-5.3:cloud", "whisper": "small", "paso": 3.0, "minimo": 0.5, "drafts": core.CAPCUT_DRAFTS,
       "vol_clips": 1.0, "vol_musica": 0.25, "musica": True, "nombre": "reel_auto_01", "rehacer": False,
       "simultaneos": 6, "saltar_repetidos": True, "formatos": list(core.ORDEN_FORMATOS), "max_por_formato": 2, "catalogo": [],
       "voz_en_off": True, "critico": True, "escenas": True, "duracion_objetivo": 35,
       # salida MP4: voz en off gratis (edge-tts), subtítulos de la voz real al medio y recorte de videos horizontales
       "voz_tts": True, "voz_nombre": "es-VE-SebastianNeural", "subs_pos": "medio", "recortar_horizontal": False,
       # ritmo: quitar las pausas muertas del habla (>0.45 s) con jump cuts y zoom alternado
       "ritmo": True}
if os.path.exists(CFG_FILE):
    CFG.update(json.load(open(CFG_FILE, encoding="utf-8")))
# Formatos añadidos en versiones posteriores a una configuración ya guardada: entran activados una sola vez.
FORMATOS_NUEVOS = ["reacciones"]


def activar_formatos_nuevos():
    """La lista de formatos guardada es anterior a FORMATOS_NUEVOS y no los conoce. Sin esto, un equipo con
    configuración vieja nunca arma «Reacciones reales» (el formato que mejor funciona) aunque el material sea justo
    ese. Se activan una sola vez; desactivarlos después en la interfaz se respeta. -> cuántos entraron."""
    if CFG.get("formatos_vistos") or not isinstance(CFG.get("formatos"), list):
        return 0
    nuevos = [f for f in FORMATOS_NUEVOS if f not in CFG["formatos"]]
    CFG["formatos"].extend(nuevos)
    CFG["formatos_vistos"] = True
    return len(nuevos)


def productos_tienda():
    """productos.json (modelos y precios sacados de la landing de DropAudio). Primero el que está junto a la app."""
    for base in (BASE, RES):
        p = os.path.join(base, "productos.json")
        if os.path.exists(p):
            return json.load(open(p, encoding="utf-8")).get("productos", [])
    return []


def importar_productos(actualizar_precios=False):
    """Suma al catálogo los productos de la tienda que falten. Con actualizar_precios, también corrige precios."""
    cat, nuevos, cambiados = list(CFG.get("catalogo") or []), 0, 0
    for p in productos_tienda():
        ya = next((c for c in cat if c["nombre"].lower() == p["nombre"].lower()), None)
        if not ya:
            cat.append({"nombre": p["nombre"], "precio": p.get("precio")}); nuevos += 1
        elif actualizar_precios and p.get("precio") is not None and ya.get("precio") != p["precio"]:
            ya["precio"] = p["precio"]; cambiados += 1
    CFG["catalogo"] = cat
    return nuevos, cambiados


_nuevos_prod, _nuevos_fmt = importar_productos()[0], activar_formatos_nuevos()
if _nuevos_prod or _nuevos_fmt:  # la primera vez (o si la tienda tiene modelos nuevos, o entró un formato nuevo) se guarda
    json.dump(CFG, open(CFG_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

LOCK = threading.Lock()
JOB = {"tarea": None, "corriendo": False, "hecho": 0, "total": 0, "mensaje": "", "ok": None, "inicio": 0, "fin": 0}
LOG, ESTADO = [], {"analisis_v": 0, "guion_v": 0, "etiq_v": 0, "modelos": [], "borrador": None, "update": None, "mp4": None}


def guardar_cfg():
    json.dump(CFG, open(CFG_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def anotar(texto, nivel="info"):
    with LOCK:
        LOG.append({"t": time.strftime("%H:%M:%S"), "nivel": nivel, "texto": texto})
        del LOG[:-300]


def evento(tipo, x):
    with LOCK:
        if tipo == "estado":
            JOB["mensaje"] = x
        elif tipo == "progreso":
            JOB["hecho"], JOB["total"] = x
        elif tipo == "fila":
            ESTADO["analisis_v"] += 1
    if tipo in ("estado", "error"):
        anotar(x, "error" if tipo == "error" else "info")


def leer(nombre):
    p = os.path.join(CFG["carpeta"], nombre)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


_previas = set()


def preparar_copias(carpeta):
    """En segundo plano, una vez por carpeta: copias H.264 de los videos HEVC para que el reproductor abra al instante."""
    if carpeta in _previas:
        return
    _previas.add(carpeta)

    def trabajar():
        for f in sorted(os.listdir(carpeta)):
            if CFG["carpeta"] != carpeta:
                return  # cambiaste de carpeta
            src = os.path.join(carpeta, f)
            if f.lower().endswith(core.VIDEO_EXT):
                try:
                    if es_hevc(src):
                        archivo_media(f, proxy=True)
                except Exception:
                    pass
    threading.Thread(target=trabajar, daemon=True).start()


def lista_archivos():
    c = CFG["carpeta"]
    if not os.path.isdir(c):
        return []
    preparar_copias(c)
    return [{"archivo": f, "foto": f.lower().endswith(core.FOTO_EXT)} for f in sorted(os.listdir(c))
            if f.lower().endswith(core.VIDEO_EXT + core.FOTO_EXT)]


def archivos():
    c = CFG["carpeta"]
    if not os.path.isdir(c):
        return {"videos": 0, "fotos": 0, "existe": False}
    fs = os.listdir(c)
    return {"videos": sum(f.lower().endswith(core.VIDEO_EXT) for f in fs),
            "fotos": sum(f.lower().endswith(core.FOTO_EXT) for f in fs), "existe": True}


# ------------------------------------------------------------------ tareas
def lanzar(tarea, fn):
    with LOCK:
        if JOB["corriendo"]:
            return False
        JOB.update(tarea=tarea, corriendo=True, hecho=0, total=0, mensaje="Empezando…", ok=None, inicio=time.time())

    def correr():
        try:
            msg = fn()
            with LOCK:
                JOB.update(ok=True, mensaje=msg)
            anotar(msg, "ok")
        except Exception as e:
            with LOCK:
                JOB.update(ok=False, mensaje=str(e))
            anotar(f"{e}\n{traceback.format_exc(limit=2)}", "error")
        finally:
            with LOCK:
                JOB.update(corriendo=False, fin=time.time())
    threading.Thread(target=correr, daemon=True).start()
    return True


def t_modelos():
    ESTADO["modelos"] = core.modelos()
    return f"{len(ESTADO['modelos'])} modelos de Ollama disponibles"


def t_actualizar():
    def prog(p):
        with LOCK:
            JOB["hecho"], JOB["total"] = p, 100
            JOB["mensaje"] = f"Descargando actualización… {p}%"
    return actualizador.aplicar(prog)


def t_descargar_modelo(modelo):
    def prog(hecho, total, estado):
        with LOCK:
            JOB["hecho"], JOB["total"] = hecho, total
            JOB["mensaje"] = f"{modelo}: {estado}" + (f" ({hecho * 100 // total}%)" if total else "")
    msg = ollama_catalogo.descargar(modelo, prog)
    try:
        ESTADO["modelos"] = core.modelos()
    except Exception:
        pass  # la descarga ya terminó bien; la lista se refrescará en la próxima consulta
    return msg


def chequear_update():
    """Una sola consulta de versión nueva, 5 s después de arrancar (nunca rompe la app)."""
    time.sleep(5)
    ESTADO["update"] = actualizador.buscar()


def t_analizar():
    datos = core.analizar(CFG["carpeta"], CFG, evento, CFG.get("rehacer"))
    n = sum(len(d["tomas"]) for d in datos.values())
    faltan = [a["archivo"] for a in lista_archivos() if a["archivo"] not in datos]
    if not datos and faltan:  # todo el lote falló: no decir «Análisis listo: 0 archivos»
        raise RuntimeError(f"No se pudo analizar ningún archivo ({len(faltan)} con error); el motivo de cada uno está en el "
                           f"Registro. Arreglado eso, vuelve a pulsar Analizar.")
    return (f"Análisis listo: {len(datos)} archivos y {n} tomas revisadas."
            + (f" · {len(faltan)} sin analizar por error (mira el Registro)" if faltan else ""))


def cfg_guion():
    return {**CFG, "productos_info": productos_tienda()}


def t_guion():
    serie = core.hacer_serie(CFG["carpeta"], cfg_guion(), evento)
    ESTADO["guion_v"] += 1; ESTADO["borrador"] = None
    return f"Serie lista: {len(serie['videos'])} reels (" + ", ".join(v["titulo"] for v in serie["videos"]) + ")."


def t_armar():
    hechos = core.armar_serie(CFG["carpeta"], CFG, evento)
    ESTADO["borrador"] = {"nombres": [n for n, _ in hechos], "durs": [round(t, 1) for _, t in hechos],
                          "nombre": ", ".join(n for n, _ in hechos), "dur": round(sum(t for _, t in hechos), 1),
                          "carpeta": CFG["carpeta"]}
    return f"{len(hechos)} borradores creados en CapCut: " + ", ".join(n for n, _ in hechos) + "."


def t_exportar(i=None, previa=False):
    """MP4 de toda la serie (i=None) o de un reel; con previa, el borrador rápido con la guía del área segura."""
    hechos = core.exportar_serie(CFG["carpeta"], CFG, evento, None if i is None else {i}, previa)
    ESTADO["mp4"] = {"previa": previa, "v": int(time.time()), "ruta_previa": hechos[0]["archivo"] if previa else None,
                     "carpeta": os.path.join(CFG["carpeta"], core.CARPETA_LISTOS),
                     "archivos": [{"nombre": os.path.basename(h["archivo"]), "segundos": h["segundos"],
                                   "medidas": h["medidas"], "avisos": h["avisos"], "gancho": h.get("gancho")} for h in hechos]}
    if previa:
        return "Vista previa lista (las zonas rojas son lo que tapa Instagram)."
    malos = sum(bool(h["avisos"]) for h in hechos)
    return (f"{len(hechos)} MP4 en «{core.CARPETA_LISTOS}», cada reel con su copy en un .txt"
            + (f" · {malos} con aviso de audio (mira el Registro)" if malos else "") + ".")


def escribir_con_modelo(prompt):
    """Una frase del modelo de texto elegido (para el copy). Lanza si no hay modelo o falla: copys usa sus reglas."""
    modelo = CFG.get("escritor") or ""
    if not modelo or modelo.startswith("("):
        raise RuntimeError("sin modelo de texto")
    return core.ollama("/api/generate", {"model": modelo, "prompt": prompt, "stream": False, "think": False},
                       timeout=60)["response"]


def t_revisar():
    serie = core.revisar_serie(CFG["carpeta"], cfg_guion(), evento)
    ESTADO["guion_v"] += 1
    return "Revisión lista: " + ", ".join(f"{v['titulo']} {v.get('revision', {}).get('puntaje', 0):.0f}/10" for v in serie["videos"])


TAREAS = {"analizar": t_analizar, "guion": t_guion, "armar": t_armar, "modelos": t_modelos, "revisar": t_revisar}


# ------------------------------------------------------------------ miniaturas
def miniatura(nombre, t):
    nombre = os.path.basename(nombre)  # nunca salir de la carpeta
    src = os.path.join(CFG["carpeta"], nombre)
    if not os.path.exists(src):
        return None
    cache = os.path.join(CFG["carpeta"], "_reel_studio", "thumbs")
    os.makedirs(cache, exist_ok=True)
    dest = os.path.join(cache, hashlib.md5(f"{nombre}@{t}".encode()).hexdigest() + ".jpg")
    if not os.path.exists(dest) and not nombre.lower().endswith(core.FOTO_EXT):
        try:  # clips más cortos que el segundo pedido (p. ej. 0,5 s): tomar la mitad del clip
            dur = core.duracion(src)
            if t >= dur:
                t = dur / 2
        except Exception:
            pass
    if not os.path.exists(dest):
        if nombre.lower().endswith(core.FOTO_EXT):
            from PIL import Image, ImageOps
            im = ImageOps.exif_transpose(Image.open(core.foto_compatible(src))).convert("RGB")
            im.thumbnail((360, 640)); im.save(dest, quality=82)
        else:
            core.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", src, "-frames:v", "1",
                      "-vf", "scale=360:-2", "-q:v", "5", dest])
    return dest if os.path.exists(dest) else None


# ------------------------------------------------------------------ reproductor
TIPOS_MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
              ".avi": "video/x-msvideo", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
              ".webp": "image/webp"}
_proxy_lock = threading.Lock()


_codecs = {}


def es_hevc(path):
    """Los videos del iPhone vienen en HEVC: el visor de Windows suele dar solo el audio."""
    if path not in _codecs:
        out = core.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                        "-of", "csv=p=0", path], text=True).stdout.strip().lower()
        _codecs[path] = out in ("hevc", "h265")
    return _codecs[path]


def archivo_media(nombre, proxy=False):
    """Ruta servible del archivo. Fotos HEIC -> JPG. Con proxy=True crea (una vez) una copia H.264 liviana
    para videos que el visor no reproduce (p. ej. HEVC del iPhone)."""
    nombre = os.path.basename(nombre)
    src = os.path.join(CFG["carpeta"], nombre)
    if not os.path.exists(src):
        return None
    if nombre.lower().endswith(core.FOTO_EXT):
        return core.foto_compatible(src)
    if not proxy and not es_hevc(src):
        return src
    cache = os.path.join(CFG["carpeta"], "_reel_studio", "preview"); os.makedirs(cache, exist_ok=True)
    dest = os.path.join(cache, os.path.splitext(nombre)[0] + ".mp4")
    with _proxy_lock:
        if not os.path.exists(dest):
            tmp = dest + ".tmp.mp4"
            core.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", "scale=-2:720", "-c:v", "libx264",
                      "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                      "-movflags", "+faststart", tmp])
            if os.path.exists(tmp):
                os.replace(tmp, dest)
    return dest if os.path.exists(dest) else None


def elegir_carpeta():
    """Diálogo nativo de Windows para elegir carpeta (proceso aparte para no chocar con el servidor)."""
    code = ("import tkinter as tk; from tkinter import filedialog; r=tk.Tk(); r.withdraw(); "
            "r.attributes('-topmost', True); print(filedialog.askdirectory(initialdir=%r) or '')" % CFG["carpeta"])
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    return out.stdout.strip().replace("/", os.sep)


def motivo_escena(c, catalogo):
    """Por qué una escena no valida, nombrando el campo (para el mensaje de /api/guion)."""
    try:
        cat = escenas.catalogo().get(c.get("escena"))
    except (OSError, ValueError):
        cat = None
    if not cat:
        return "la plantilla no existe."
    if str(c.get("paso", "")) not in cat["pasos"]:
        return f"el paso «{c.get('paso')}» no admite esta plantilla (admite: {', '.join(cat['pasos'])})."
    datos = c.get("datos") if isinstance(c.get("datos"), dict) else {}
    for var, cfg in cat["variables"].items():
        if var == "imagen":
            continue
        v = datos.get(var)
        if cfg["tipo"] == "string":
            if not isinstance(v, str) or not v.strip():
                return f"el campo «{var}» está vacío."
        else:
            x = escenas._numero(v)
            if x is None:
                return f"el campo «{var}» no es un número."
            nombre = datos.get("producto") if var == "precio" else str(datos.get(var.replace("_precio", "_nombre"), ""))
            real = escenas._precio_catalogo(nombre, catalogo)
            varios = escenas.ambiguos(nombre, catalogo)
            if real is None and varios:
                return (f"«{nombre}» puede ser {' o '.join('«%s»' % v for v in varios)}: escribe el nombre completo "
                        f"(campo «{var}»).")
            if real is None:
                return f"«{nombre}» no está en tu catálogo de productos con precio (campo «{var}»)."
            if abs(real - x) > 0.005:
                return f"el campo «{var}» vale {x:g} pero «{nombre}» cuesta {real:g} en tu catálogo."
    return "revisa los textos, el precio y el paso."


_ESC_CACHE = [0.0, None]


def estado_escenas():
    """{"disponible", "motivo"} de las escenas animadas. Un fallo no se cachea en escenas.py (por si ffmpeg/node
    aparecen en una carpeta que ya estaba en el PATH; si no, hay que reiniciar Reel Studio), así que aquí se reusa
    30 s para no lanzar `node --version` en cada sondeo de la interfaz."""
    if _ESC_CACHE[1] is None or time.time() - _ESC_CACHE[0] > 30:
        _ESC_CACHE[0], _ESC_CACHE[1] = time.time(), dict(zip(("disponible", "motivo"), escenas.disponible()))
    return _ESC_CACHE[1]


# ------------------------------------------------------------------ HTTP
class H(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/":
            b = open(os.path.join(RES, "studio.html"), "rb").read()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
        elif u.path == "/api/ollama/buscar":  # ?q=&c= -> {"fuente": "web"|"lista", "modelos": [...]}
            self._json(ollama_catalogo.buscar(q.get("q", [""])[0], q.get("c", [""])[0]))
        elif u.path == "/api/estado":
            v = int(q.get("av", ["-1"])[0]); gv = int(q.get("gv", ["-1"])[0]); ev = int(q.get("ev", ["-1"])[0])
            with LOCK:
                job = dict(JOB); log = LOG[-120:]
            out = {"version": version.__version__, "cfg": CFG, "archivos": archivos(), "modelos": ESTADO["modelos"], "job": job, "log": log,
                   "borrador": ESTADO["borrador"], "mp4": ESTADO["mp4"], "analisis_v": ESTADO["analisis_v"], "guion_v": ESTADO["guion_v"],
                   "etiq_v": ESTADO["etiq_v"], "update": ESTADO["update"],
                   "ahora": time.time(), "escenas": estado_escenas(),
                   "resultados": resultados.leer()["reels"], "ganadores": resultados.bloque_texto()}
            if v != ESTADO["analisis_v"]:
                a = leer("analisis.json")
                out["analisis"] = core.aplicar_etiquetas(a, core.leer_etiquetas(CFG["carpeta"]), CFG["catalogo"]) if a else a
            if ev != ESTADO["etiq_v"]:
                out["etiquetas"] = core.leer_etiquetas(CFG["carpeta"]) if os.path.isdir(CFG["carpeta"]) else {}
                out["lista"] = lista_archivos()
            if gv != ESTADO["guion_v"]:
                out["guion"] = core.leer_serie(CFG["carpeta"], CFG.get("nombre", "reel_auto_01"))
            if q.get("fmt"):
                out["formatos"] = {k: {"titulo": f["titulo"], "kicker": f["kicker"], "pasos": f["pasos"],
                                       "nucleo": f["nucleo"],
                                       # «Sugerir ganchos»: primero los que ya ganaron vistas, después los del formato
                                       "ganchos": ganchos.sugerir(k)}
                                   for k, f in core.FORMATOS.items()}
                out["orden_formatos"] = core.ORDEN_FORMATOS
                try:
                    out["catalogo_escenas"] = escenas.catalogo()
                except (OSError, ValueError):
                    out["catalogo_escenas"] = {}
            self._json(out)
        elif u.path == "/media":  # video/foto para el reproductor, con soporte de Range (para adelantar)
            if q.get("previa"):  # la vista previa del último reel revisado
                p = (ESTADO["mp4"] or {}).get("ruta_previa")
            elif q.get("listo"):  # un MP4 ya exportado
                p = os.path.join(CFG["carpeta"], core.CARPETA_LISTOS, os.path.basename(q["listo"][0]))
            else:
                p = archivo_media(q.get("f", [""])[0], q.get("proxy", ["0"])[0] == "1")
            if p and not os.path.exists(p):
                p = None
            if not p:
                self.send_response(404); self.end_headers(); return
            tam = os.path.getsize(p); ini, fin = 0, tam - 1
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                a, _, b = rng[6:].split(",")[0].partition("-")
                if a:
                    ini, fin = int(a), (int(b) if b else tam - 1)
                else:
                    ini = max(0, tam - int(b))
                fin = min(fin, tam - 1)
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", TIPOS_MIME.get(os.path.splitext(p)[1].lower(), "application/octet-stream"))
            self.send_header("Accept-Ranges", "bytes"); self.send_header("Content-Length", str(fin - ini + 1))
            if rng:
                self.send_header("Content-Range", f"bytes {ini}-{fin}/{tam}")
            self.end_headers()
            try:
                with open(p, "rb") as f:
                    f.seek(ini); falta = fin - ini + 1
                    while falta > 0:
                        trozo = f.read(min(1 << 20, falta))
                        if not trozo:
                            break
                        self.wfile.write(trozo); falta -= len(trozo)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # el visor cortó la descarga al adelantar: normal
        elif u.path == "/thumb":
            p = miniatura(q.get("f", [""])[0], float(q.get("t", ["0"])[0]))
            if not p:
                self.send_response(404); self.end_headers(); return
            self.send_response(200); self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "max-age=86400"); self.end_headers()
            self.wfile.write(open(p, "rb").read())
        else:
            self.send_response(404); self.end_headers()

    def _origen_valido(self):
        """Anti-CSRF: una página web externa no puede disparar acciones POST contra el servidor local."""
        o = self.headers.get("Origin")
        if o is None:
            return True
        puerto = self.server.server_address[1]
        return o in (f"http://127.0.0.1:{puerto}", f"http://localhost:{puerto}")

    def do_POST(self):
        if not self._origen_valido():
            self._json({"ok": False, "error": "Origen no permitido"}, 403)
            return
        u = urlparse(self.path)
        try:
            if u.path == "/api/cfg":
                nuevo = self._body()
                cambio_carpeta = nuevo.get("carpeta") and nuevo["carpeta"] != CFG["carpeta"]
                CFG.update({k: v for k, v in nuevo.items() if k in CFG}); guardar_cfg()
                if cambio_carpeta:
                    ESTADO["analisis_v"] += 1; ESTADO["guion_v"] += 1; ESTADO["etiq_v"] += 1; ESTADO["borrador"] = None
                self._json({"ok": True})
            elif u.path == "/api/usar_carpeta":
                c = self._body().get("carpeta", "")
                if c and os.path.isdir(c):
                    CFG["carpeta"] = c; guardar_cfg()
                    ESTADO["analisis_v"] += 1; ESTADO["guion_v"] += 1; ESTADO["etiq_v"] += 1; ESTADO["borrador"] = None
                self._json({"carpeta": CFG["carpeta"]})
            elif u.path == "/api/elegir_carpeta":
                c = elegir_carpeta()
                if c:
                    CFG["carpeta"] = c; guardar_cfg()
                    ESTADO["analisis_v"] += 1; ESTADO["guion_v"] += 1; ESTADO["etiq_v"] += 1; ESTADO["borrador"] = None
                self._json({"carpeta": CFG["carpeta"]})
            elif u.path == "/api/actualizar":
                u_ = ESTADO["update"]
                ok = bool(u_ and u_.get("nueva")) and lanzar("actualizar", t_actualizar)
                self._json({"ok": ok}, 200 if ok else 409)
            elif u.path == "/api/ollama/descargar":  # {"modelo": "gemma3:4b"}
                modelo = str(self._body().get("modelo", "")).strip()
                if not ollama_catalogo.nombre_valido(modelo):
                    self._json({"ok": False, "error": "Nombre de modelo no válido"}, 400)
                else:
                    ok = lanzar("descargar_modelo", lambda: t_descargar_modelo(modelo))
                    self._json({"ok": ok}, 200 if ok else 409)
            elif u.path.startswith("/api/tarea/"):
                nombre = u.path.rsplit("/", 1)[1]
                ok = nombre in TAREAS and lanzar(nombre, TAREAS[nombre])
                self._json({"ok": ok}, 200 if ok else 409)
            elif u.path == "/api/etiquetas":  # {"archivos": [...], "cambios": {"tipo"|"producto"|"nota": valor}}
                b = self._body(); etiq = core.leer_etiquetas(CFG["carpeta"])
                cambios = {k: (v or "").strip() for k, v in b.get("cambios", {}).items() if k in ("tipo", "producto", "nota")}
                if isinstance(b.get("cambios", {}).get("marcas"), list):  # [{"t": 12.3, "texto": "..."}]
                    cambios["marcas"] = sorted(({"t": round(float(m.get("t", 0)), 1), "texto": str(m.get("texto", "")).strip()}
                                                for m in b["cambios"]["marcas"] if str(m.get("texto", "")).strip()),
                                               key=lambda m: m["t"])
                nombres = {x["archivo"] for x in lista_archivos()}
                for a in b.get("archivos", []):
                    if a in nombres:
                        etiq[a] = {**etiq.get(a, {}), **cambios}
                prod = cambios.get("producto")
                if prod and not any(p["nombre"].lower() == prod.lower() for p in CFG["catalogo"]):
                    CFG["catalogo"].append({"nombre": prod, "precio": None}); guardar_cfg()
                etiq = core.guardar_etiquetas(CFG["carpeta"], etiq)
                ESTADO["etiq_v"] += 1; ESTADO["analisis_v"] += 1
                self._json({"ok": True, "etiquetas": etiq})
            elif u.path == "/api/catalogo/importar":  # vuelve a leer productos.json (modelos y precios de la tienda)
                nuevos, cambiados = importar_productos(actualizar_precios=True); guardar_cfg()
                ESTADO["etiq_v"] += 1; ESTADO["analisis_v"] += 1
                self._json({"ok": True, "catalogo": CFG["catalogo"], "nuevos": nuevos, "cambiados": cambiados,
                            "hay_archivo": bool(productos_tienda())})
            elif u.path == "/api/catalogo":  # [{"nombre": "KZ Castor", "precio": 25}]
                cat = []
                for p in self._body().get("catalogo", []):
                    n = (p.get("nombre") or "").strip()
                    if n and not any(c["nombre"].lower() == n.lower() for c in cat):
                        try:
                            pr = float(p["precio"]) if p.get("precio") not in (None, "") else None
                        except (TypeError, ValueError):
                            pr = None
                        cat.append({"nombre": n, "precio": pr})
                CFG["catalogo"] = cat; guardar_cfg()
                ESTADO["etiq_v"] += 1; ESTADO["analisis_v"] += 1
                self._json({"ok": True, "catalogo": cat})
            elif u.path == "/api/exportar":  # {"i": n | null, "previa": bool}: MP4 de un reel o de toda la serie
                b = self._body(); i = b.get("i")
                ok = lanzar("exportar", lambda: t_exportar(None if i is None else int(i), bool(b.get("previa"))))
                self._json({"ok": ok}, 200 if ok else 409)
            elif u.path == "/api/copy":  # {"i": n}: caption + primer comentario de ese reel (se guarda en el guion)
                i = int(self._body().get("i", 0))
                serie = core.leer_serie(CFG["carpeta"], CFG.get("nombre", "reel_auto_01"))
                serie["videos"][i]["copy"] = copys.generar(serie["videos"][i], CFG["catalogo"], escribir_con_modelo)
                core.guardar_serie(CFG["carpeta"], serie); ESTADO["guion_v"] += 1
                self._json({"ok": True, "guion": serie, "guion_v": ESTADO["guion_v"]})
            elif u.path == "/api/abrir_listos":  # abre la carpeta de los MP4 en el Explorador
                c = os.path.join(CFG["carpeta"], core.CARPETA_LISTOS)
                ok = os.path.isdir(c) and hasattr(os, "startfile")
                if ok:
                    os.startfile(c)
                self._json({"ok": ok, "carpeta": c})
            elif u.path == "/api/resultados":  # vistas del reel publicado: {"nombre", "vistas", "me_gusta", "fecha"...,
                # "variantes": {"C": {"gancho": "...", "vistas": 1196}} — alimenta lo que el sistema promociona
                b = self._body()
                nombre = (b.get("nombre") or "").strip()
                if not nombre:
                    return self._json({"ok": False, "error": "Falta el nombre del reel."}, 400)
                reg = resultados.registrar(nombre, b)
                if isinstance(b.get("variantes"), dict) and b["variantes"]:
                    resultados.variantes_def(nombre, b["variantes"])
                    reg = resultados.leer()["reels"][nombre]
                self._json({"ok": True, "reel": reg})
            elif u.path == "/api/editor_fino":  # {"i": reel, "c": clip}: abre la escena en el Studio de
                # HyperFrames (el editor fino: timeline vivo y revisión visual antes de que entre al reel)
                b = self._body()
                ok_node, motivo = escenas.disponible()
                if not ok_node:
                    return self._json({"ok": False, "error": motivo}, 400)
                serie = core.leer_serie(CFG["carpeta"], CFG.get("nombre", "reel_auto_01"))
                try:
                    c = serie["videos"][int(b.get("i", 0))]["clips"][int(b.get("c", 0))]
                except (IndexError, ValueError, TypeError, KeyError):
                    return self._json({"ok": False, "error": "No encontré esa escena en el guion."}, 400)
                datos = core.validar_escena_clip(c, CFG.get("catalogo", []))
                if not datos:
                    return self._json({"ok": False, "error": motivo_escena(c, CFG.get("catalogo", []))}, 400)
                url = escenas.abrir_studio(c["escena"], datos["datos"], datos["segundos"])
                self._json({"ok": True, "url": url})
            elif u.path == "/api/completar_voz":  # {"i": n}: rellena los huecos de voz en off de ese reel
                i = int(self._body().get("i", 0))
                serie = core.leer_serie(CFG["carpeta"], CFG.get("nombre", "reel_auto_01"))
                v = serie["videos"][i]; prod = v.get("producto")
                info = next((x for x in productos_tienda() if prod and x["nombre"].lower() == prod.lower()), None)
                core.completar_voz(v, v.get("formato", "asi_compras"), prod, core.precio_de(prod, CFG["catalogo"]), info)
                core.guardar_serie(CFG["carpeta"], serie); ESTADO["guion_v"] += 1
                self._json({"ok": True, "guion": serie, "guion_v": ESTADO["guion_v"]})
            elif u.path == "/api/guion":  # recibe la serie completa {"videos": [...]}
                serie = self._body()
                datos = leer("analisis.json") or {}
                for n, sel in enumerate(serie.get("videos", [])):  # una escena editada que no valida se rechaza (no se descarta en silencio)
                    for i, c in enumerate(sel.get("clips", [])):
                        if core.es_escena(c) and not core.validar_escena_clip(c, CFG.get("catalogo", [])):
                            return self._json({"ok": False, "error": f"Reel «{sel.get('titulo') or n + 1}», clip {i + 1}, escena "
                                               f"«{c.get('escena')}»: {motivo_escena(c, CFG.get('catalogo', []))}"}, 400)
                for sel in serie.get("videos", []):
                    for c in sel.get("clips", []):
                        if not core.es_escena(c):  # una escena no tiene tramo: su duración sale de sus textos
                            c["hasta"] = float(c.get("desde", 0)) + float(c.get("segundos", 0))
                    core.validar(sel, datos, catalogo=CFG.get("catalogo", []))
                    sel["nombre"] = (sel.get("nombre") or "reel").strip()
                serie.setdefault("avisos", [])
                core.guardar_serie(CFG["carpeta"], serie)
                ESTADO["guion_v"] += 1
                self._json({"ok": True, "guion": serie, "guion_v": ESTADO["guion_v"]})
            else:
                self.send_response(404); self.end_headers()
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def log_message(self, *a):
        pass


def iniciar_servidor(puerto=PUERTO):
    """Arranca el servidor en un hilo y devuelve la URL (puerto=0 -> uno libre)."""
    srv = ThreadingHTTPServer(("127.0.0.1", puerto), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    lanzar("modelos", t_modelos)
    threading.Thread(target=chequear_update, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PUERTO), H)
    url = f"http://127.0.0.1:{PUERTO}/"
    print(f"Reel Studio abierto en {url}  (cierra esta ventana para apagarlo)")
    lanzar("modelos", t_modelos)
    threading.Thread(target=chequear_update, daemon=True).start()
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
