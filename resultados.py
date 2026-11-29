"""Ciclo de resultados: lo que la gente dice con sus vistas vuelve al sistema.

Cada reel publicado se registra aquí con sus vistas (y, si se probó, la de cada gancho A/B/C/D).
Ese dato manda: «reel26_sin-pixelar_gancho-C» llegó a 1196 vistas orgánicas con «Preguntó si servían
para gaming… y mira su reacción», unas 6-10 veces lo normal; con eso [[ganchos.prompts_y_sugerencias]]
saben qué fórmula defender, y el crítico deja de premiar solo lo técnico.

El archivo vive en ``rutas.datos()`` (junto a studio_config.json): sobrevive a actualizar el .exe y a
cambiar de carpeta de videos. Todo lo que entra puede estar a mano (el guion se pega del telefono) — no
se exige la estructura exacta, se completa con lo que falte.
"""
import json
import os

import rutas

ARCHIVO = "resultados.json"
CAMPOS = ("vistas", "me_gusta", "comentarios", "guardados", "fecha", "formato", "gancho", "notas")


def _ruta():
    return os.path.join(rutas.datos(), ARCHIVO)


def leer():
    """El registro completo, o un registro vacío si no existe (nunca falla: sin datos no hay lecciones)."""
    try:
        r = json.load(open(_ruta(), encoding="utf-8"))
    except (OSError, ValueError):
        return {"reels": {}}
    return r if isinstance(r, dict) and isinstance(r.get("reels"), dict) else {"reels": {}}


def _guardar(r):
    os.makedirs(rutas.datos(), exist_ok=True)
    with open(_ruta(), "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


NUMERICAS = ("vistas", "me_gusta", "comentarios", "guardados")


def registrar(nombre, campos):
    """Añade o actualiza el registro de un reel (por su nombre, el mismo del MP4). Devuelve el registro nuevo.
    Los campos vacíos o desconocidos no tocan lo que ya estaba («variantes» es la excepción: se reemplaza entera).
    Los campos numéricos llegan como texto de la interfaz: se convierten aquí."""
    r = leer()
    actual = dict(r["reels"].get(nombre) or {})
    for k, v in (campos or {}).items():
        if k == "variantes" and isinstance(v, dict):  # el dueño editó los ganchos de prueba: lo que vino es la verdad
            actual[k] = v
        elif k in CAMPOS and v not in (None, ""):
            n = _num(v) if k in NUMERICAS else None
            actual[k] = n if n is not None else v
    actual.setdefault("nombre", nombre)
    r["reels"][nombre] = actual
    _guardar(r)
    return actual


def variantes_def(nombre, variantes):
    """Vistas de los ganchos de prueba A/B/C/D: {"C": {"gancho": "...", "vistas": 1196}, ...}.
    `variantes` acepta {"C": {"gancho","vistas"}} o {"C": 1196} (solo el número)."""
    limpio = {}
    for k, v in (variantes or {}).items():
        letra = str(k).upper()[:1]
        if isinstance(v, dict):
            v = dict(v)
            v["letra"] = letra
            limpio[letra] = v
        elif _num(v) is not None:
            limpio[letra] = {"letra": letra, "vistas": int(v)}
    if not limpio:
        return
    return registrar(nombre, {"variantes": limpio})


def ganadores(reg=None):
    """[(vistas, "gancho", formato, "reel")] de TODOS los ganchos medidos: el principal de cada reel y sus
    variantes A/B/C/D, ordenados por vistas reales descendente. Sin vistas no entra el gancho."""
    r = reg if reg is not None else leer()
    out = []
    for nombre, d in (r.get("reels") or {}).items():
        pares = [(d.get("gancho"), _num(d.get("vistas")))] + [
            (v.get("gancho"), _num(v.get("vistas"))) for v in (d.get("variantes") or {}).values()]
        for g, n in pares:
            if g and n:
                out.append((n, " ".join(str(g).split()), d.get("formato"), nombre))
    return sorted(out, key=lambda x: -x[0])


def bloque_texto(reg=None, top=4):
    """«Lo que ha funcionado» para los prompts: las lecciones en texto, o "" si aún no hay nada medido."""
    g = ganadores(reg)[:top]
    if not g:
        return ""
    return "\n".join(f"- «{h}» — {n} vistas" + (f" (formato {f})" if f else "") for n, h, f, _ in g)


def mejor_formato(reg=None):
    """El formato del gancho con más vistas medidas, o None cuando no hay lecciones todavía."""
    g = ganadores(reg)
    return next((f for _, _, f, _ in g if f), None)
