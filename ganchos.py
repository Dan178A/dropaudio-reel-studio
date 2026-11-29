"""Los ganchos en un solo punto: la estrategia aprobada, los patrones que sirven y los que YA ganaron.

Antes esto vivía repartido (un ejemplo en FORMATOS, la fórmula en un comentario, los ganadores medidos
solo en la cabeza del dueño): el prompt del guion pedía «frase corta, máx. 7 palabras» y volvía a
empezar de cero cada reel. Aquí está lo aprendido de una vez:

- La regla madre (28/9/2026): el reel hace SENTIR el problema o abre una historia real ANTES de tocar
  el producto. Nunca se abre con el producto.
- El patrón que ha ganado (reel26, gancho C, 1196 vistas orgánicas): un cliente real pregunta algo,
  el gancho NO lo resuelve y promete la reacción («…y mira su reacción») — un bucle que el reel debe
  cerrar con la voz real del cliente. Ganó 6-10 veces a la pregunta retórica (A), al POV (B) y al
  miedo (D) probados en el mismo reel.
"""
import resultados

# La fórmula que ya tiene datos (el gancho C de reel26). Sirve desde el primer día; si el dueño registra
# el mismo reel en resultados.json, el dato fresco pisa esta semilla (el gancho exacto repite y se dedup).
SEMILLA = [(1196, "Preguntó si servían para gaming… y mira su reacción", "reacciones")]

ESTRATEGIA = """GANCHOS (esto manda):
- El gancho hace sentir el problema o abre una historia ANTES de nombrar el producto. NUNCA abras con el
  producto ni con la marca.
- El patrón que mejor ha funcionado: historia real de un cliente + una pregunta que NO se resuelve + la
  promesa de su reacción («…y mira su reacción»). El reel la cierra después con la voz real del cliente.
- Si el gancho dice «2/3/5 cosas», en pantalla aparecen exactamente esas, numeradas, sin saltos.
- Deja un bucle abierto: que alguien quiera VER cómo termina.
- Frase corta (máx. 7 palabras dichas, más corta aún leída) y su promesa debajo."""


def _limpio(g):
    return " ".join(str(g or "").split()).strip()


def _sin_producto(gancho, producto):
    """El gancho sin el nombre del producto delante (de «KZ Castor: ¿original o réplica?» a la pregunta):
    los ganchos ganadores enseñan una PREGUNTA, no un modelo. Si tras quitarlo queda el nombre solo, no sirve."""
    g, p = _limpio(gancho), (producto or "").strip()
    if p and g.lower().startswith(p.lower()):
        g = g[len(p):].lstrip(" :.,-–—")
    return "" if (p and g.lower() == p.lower()) else g


def sugerir(formato, gancho_actual=None, producto=None, reg=None, maximo=6):
    """Ganchos de prueba (B/C/D…) para el formato, sin repetir el gancho principal: primero los medidos del
    mismo formato (SEMILLA + resultados.json, por vistas), después los de otros formatos, después los del
    formato en FORMATOS (los que escribió el dueño)."""
    fmt_hooks = []
    try:
        from reel_studio import FORMATOS  # en tests ligeros a veces no importa reel_studio (pesa al cargar)
        fmt_hooks = [g.strip() for g in (FORMATOS.get(formato) or {}).get("ganchos") or [] if g.strip()]
    except ImportError:
        pass

    medidos = list(SEMILLA) + [(n, g, f) for n, g, f, _ in resultados.ganadores(reg)]
    medidos.sort(key=lambda x: (x[2] != formato, -x[0]))  # primero lo ganado en ESTE formato, luego por vistas
    vistos = {_limpio(gancho_actual).lower()}
    out = []
    for _, g, _ in medidos + [(0, g, formato) for g in fmt_hooks]:
        g = _sin_producto(g, producto)
        if g and g.lower() not in vistos:
            vistos.add(g.lower())
            out.append(g)
    return out[:maximo]
