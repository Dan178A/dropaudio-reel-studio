"""Copy de cada reel para Instagram y Facebook: caption, primer comentario para fijar y hashtags.

Sigue las reglas de la marca: la primera línea es el problema o la pregunta del cliente (no el nombre del
producto), lista corta con ✅, zonas y envíos, el CTA fijo («Comenta ASESORÍA…», que dispara el DM automático)
y 5 hashtags. Los precios salen SOLO del catálogo de la app; nunca nombres, teléfonos ni pagos de clientes.

``generar(sel, catalogo, escribir=None)`` arma el copy por reglas. Con ``escribir`` (una función
prompt -> texto, p. ej. el modelo de Ollama) se le pide al modelo solo la segunda línea; si falla o se pasa
de largo, queda la de reglas. La parte fija nunca la escribe el modelo.
"""
import re

CTA = "👉 Comenta ASESORÍA o escríbenos al 0422-1609357"
ZONAS = "📍 Caracas, Guarenas y Guatire en moto · 📦 Envíos a toda Venezuela"
HASHTAGS = "#audifonoskz #kzvenezuela #audifonoscaracas #iem #dropaudioccs"
ENTREGA = ["Te lo llevamos en moto, sellado y original", "Lo conectas y lo escuchas ahí mismo",
           "Solo si te gusta, pagas", "7 días de garantía"]
PUNTOS = {
    "unboxing": ["Original y sellado de fábrica", "Lo abrimos para que veas todo lo que trae",
                 "Lo pruebas antes de pagar", "7 días de garantía"],
    "review": ["Lo conectamos y lo escuchamos sin filtro", "Original y sellado", "Lo pruebas antes de pagar",
               "7 días de garantía"],
    "educativo": ["Original y sellado", "Te asesoramos según tu teléfono y lo que escuchas",
                  "Lo pruebas antes de pagar", "7 días de garantía"],
}
SEGUNDA = {
    "unboxing": "Lo abrimos frente a ti para que veas qué trae la caja antes de comprarlo.",
    "review": "Lo conectamos y te contamos cómo suena de verdad.",
    "educativo": "Esto es lo que conviene saber antes de comprarlo.",
    "entregas": "Así llega tu pedido: en moto, sellado, y lo pruebas antes de pagar.",
    "asi_compras": "Así compras con nosotros: eliges, te lo llevamos, lo pruebas y solo entonces pagas.",
    "reacciones": "Día de entregas en moto y en todas pasó lo mismo: el cliente los prueba ahí mismo y después paga.",
}


def _corto(nombre):
    return re.sub(r"\s*\([^)]*\)", "", nombre or "").strip()


def _precio(producto, catalogo):
    for p in catalogo or []:
        if producto and p.get("nombre", "").lower() == producto.lower() and isinstance(p.get("precio"), (int, float)):
            return p["precio"]
    return None


def _primera(gancho):
    g = " ".join((gancho or "").split())
    return g if g.endswith(("?", "!", "…", "👇", ".")) else g + " 👇"


def generar(sel, catalogo=None, escribir=None):
    """{"caption", "comentario"} para el reel `sel` (un video de serie.json)."""
    formato, producto = sel.get("formato", "asi_compras"), sel.get("producto")
    segunda = SEGUNDA.get(formato, SEGUNDA["asi_compras"])
    if escribir:
        try:
            narr = " ".join(n.get("texto", "") for n in sel.get("narracion", []))[:600]
            r = escribir(
                "Eres el redactor de DropAudio CCS (audífonos KZ originales en Venezuela; entrega en moto; el cliente "
                "prueba antes de pagar). Escribe UNA sola frase (máx. 22 palabras, español venezolano cercano, sin "
                "emojis, sin hashtags, sin precios ni teléfonos) que siga a este gancho de un reel y cuente qué se "
                f"ve:\nGancho: {sel.get('gancho', '')}\nProducto: {producto or 'varios'}\nLo que dice el reel: {narr}\n"
                "Responde solo con la frase.")
            r = " ".join(str(r or "").replace('"', "").split())
            if 20 <= len(r) <= 200 and not re.search(r"[#$@]|\d{4}", r):
                segunda = r
        except Exception:
            pass  # sin modelo queda la frase de reglas
    lineas = [_primera(sel.get("gancho")), segunda, ""]
    lineas += ["✅ " + p for p in PUNTOS.get(formato, ENTREGA)]
    precio = _precio(producto, catalogo)
    if producto:
        lineas += ["", f"🎧 {_corto(producto)}" + (f" · ${precio:g}" if precio is not None else "")]
    lineas += ["", ZONAS, "", CTA, "", HASHTAGS]
    comentario = (f"¿Ya conocías el {_corto(producto)}? Cuéntanos qué usas ahora 👇" if producto
                  else "¿Cuál te llevarías tú? 👇")
    return {"caption": "\n".join(lineas), "comentario": comentario}


def en_texto(copy, ganchos=()):
    """El .txt que acompaña al MP4: listo para copiar y pegar al publicar."""
    out = ["CAPTION (Instagram + Facebook)", "", copy.get("caption", ""), "", "PRIMER COMENTARIO (fijar)", "",
           copy.get("comentario", "")]
    if ganchos:
        out += ["", "GANCHOS DE PRUEBA (cambia solo la primera línea del caption)", ""]
        out += [f"{'BCDEF'[k]}: {_primera(g)}" for k, g in enumerate(ganchos)]
    return "\n".join(out) + "\n"
