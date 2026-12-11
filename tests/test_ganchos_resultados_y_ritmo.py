"""La fórmula de los ganchos que ya ganaron (ganchos.py + resultados.py), los chequeos nuevos del crítico
y el ritmo (quitar pausas muertas con jump cuts). Sin ffmpeg salvo la prueba de la línea de tiempo."""
import os
import sys

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import ganchos  # noqa: E402
import resultados  # noqa: E402
import reel_studio as rs  # noqa: E402
import rutas  # noqa: E402

import shutil  # noqa: E402
import subprocess  # noqa: E402

FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg no disponible")
GANADOR = "Preguntó si servían para gaming… y mira su reacción"
CFG = {"musica": True, "voz_en_off": True, "vol_clips": 1.0, "vol_musica": 0.25, "subs_pos": "medio"}


@pytest.fixture
def datos_usuario(tmp_path, monkeypatch):
    """resultados.json escribe en rutas.datos(): en tests lo manda a una carpeta suelta."""
    monkeypatch.setattr(rutas, "datos", lambda: str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------- resultados: el ciclo que faltaba
def test_registrar_y_leer_resultados(datos_usuario):
    r = resultados.registrar("reel26_gancho-C", {"vistas": "1196", "formato": "reacciones", "gancho": GANADOR,
                                                 "fecha": "2026-11-12", "cosa_rara": ("no entra",)})
    assert r["vistas"] == 1196 and "cosa_rara" not in r and resultados.leer()["reels"]
    resultados.registrar("reel26_gancho-C", {"vistas": 1240})  # actualiza, no duplica
    assert len(resultados.leer()["reels"]) == 1 and resultados.leer()["reels"]["reel26_gancho-C"]["vistas"] == 1240
    assert resultados.ganadores() == [(1240, GANADOR, "reacciones", "reel26_gancho-C")]
    assert resultados.mejor_formato() == "reacciones" and GANADOR in resultados.bloque_texto()


def test_variantes_alimentan_ganadores(datos_usuario):
    resultados.registrar("reel26", {"vistas": 210, "formato": "reacciones", "gancho": "¿Pagarías unos audífonos sin escucharlos primero?"})
    resultados.variantes_def("reel26", {"C": {"gancho": GANADOR, "vistas": 1196}, "B": 140})
    g = resultados.ganadores()
    assert g[0][:3] == (1196, GANADOR, "reacciones")
    assert any(v == 210 for v, *_ in g) and not any(v == 140 for v, *_ in g)  # «B» sin gancho: no entra (no se usa)


def test_sin_datos_sale_vacio_y_sin_romper(tmp_path, monkeypatch):
    monkeypatch.setattr(rutas, "datos", lambda: str(tmp_path))
    assert resultados.leer()["reels"] == {}
    assert resultados.ganadores() == [] and resultados.bloque_texto() == "" and resultados.mejor_formato() is None


# ---------------------------------------------------------------- ganchos: estrategia y sugerencias
def test_la_estrategia_esta_en_un_solo_punto():
    texto = ganchos.ESTRATEGIA
    assert "NUNCA" in texto and "reacción" in texto and "bucle" in texto.lower()


def test_sugerir_pone_al_ganador_primero(datos_usuario):
    resultados.registrar("otro", {"vistas": 50, "formato": "unboxing", "gancho": "¿Miedo a que te estafen?"})
    out = ganchos.sugerir("reacciones")
    assert out[0] == GANADOR                          # la semilla (reel26-C) va aunque no haya nada registrado
    assert len(out) == len(set(out))                  # sin repetidos


def test_sugerir_no_repite_el_gancho_principal_ni_abre_con_producto(datos_usuario):
    out = ganchos.sugerir("reacciones", gancho_actual="¿Pagarías unos audífonos sin escucharlos primero?",
                          producto="KZ Castor Pro", reg=None)
    assert "¿Pagarías unos audífonos sin escucharlos primero?" not in out
    for g in out:
        assert not g.lower().startswith("kz castor pro".lower())


def test_gancho_con_producto_delante_se_quita():
    assert ganchos._sin_producto("KZ Castor Pro: ¿original o réplica?", "KZ Castor Pro") == "¿original o réplica?"
    assert ganchos._sin_producto("¿Miedo a que te estafen?", "KZ Castor Pro") == "¿Miedo a que te estafen?"
    assert ganchos._sin_producto("KZ Castor Pro", "KZ Castor Pro") == ""


# ---------------------------------------------------------------- crítico: los chequeos de la fórmula
def _clips(**extra):
    base = {"archivo": "a.mp4", "foto": False, "desde": 0.0, "segundos": 10.0, "paso": "gancho", "audio": True}
    return dict(base, **extra)


def test_critico_marca_gancho_que_abre_con_producto():
    sel = {"formato": "review", "producto": "KZ EDX Pro X", "gancho": "KZ EDX Pro X: ¿original o réplica?",
           "promesa": "", "clips": [_clips(), _clips(paso="1"), _clips(paso="cta")]}
    probs, graves = rs.chequeos(sel, {})
    assert any("abre con" in p for p in probs) and graves >= 1
    okay = dict(sel, gancho="¿Suenan bien de verdad? Te lo pruebo")
    gr2 = rs.chequeos(okay, {})[1]
    assert gr2 == graves - 1  # todo lo demás pesa igual: solo el gancho cambia el veredicto


def test_critico_marca_promesa_contada_incumplida():
    sel = {"formato": "educativo", "gancho": "3 cosas del EDX antes de comprarlo", "promesa": "",
           "clips": [_clips(paso="gancho", audio=True), _clips(paso="1", audio=True), _clips(paso="2", audio=True)]}
    probs, _ = rs.chequeos(sel, {})
    assert any("promete 3" in p for p in probs)
    sel3 = dict(sel, clips=sel["clips"] + [_clips(paso="3", audio=True)])
    assert not any("promete 3" in p for p in rs.chequeos(sel3, {})[0])


def test_critico_exige_voz_real_y_bucle_cerrado_en_reacciones():
    datos = {"a.mp4": {"tomas": [{"tipo": "otro", "inicio": 0.0, "dur": 10.0, "usable": 1.0, "interes": 1.0,
                                  "descripcion": "producto", "repetida": False}]}}
    sel = {"formato": "reacciones", "gancho": "Preguntó si servían para gaming…", "promesa": "…y mira su reacción",
           "clips": [_clips(audio=False, segundos=8.0), _clips(paso="1", audio=False, desde=8.0, segundos=8.0),
                     _clips(paso="1", audio=False, desde=16.0, segundos=8.0)]}
    probs, graves = rs.chequeos(sel, datos)
    assert any("Reacciones reales» abre" in p for p in probs)
    assert any("bucle" in p for p in probs) and graves >= 3
    bien = dict(sel, clips=[_clips(segundos=8.0, habla=[{"ini": 0.2, "fin": 6.0, "texto": "preguntó si servían para gaming",
                                                         "completa": True}]),
                            _clips(paso="1", desde=8.0, segundos=8.0, audio=True)])
    probs2, gr2 = rs.chequeos(bien, datos)
    assert not any("Reacciones reales» abre" in p or "bucle" in p for p in probs2) and gr2 < graves


# ---------------------------------------------------------------- ritmo: pausas muertas fuera, jump cuts
def test_segmentos_con_ritmo_corta_solo_pausas_largas():
    habla = [{"ini": 0.2, "fin": 1.4, "texto": "primera frase", "completa": True},
             {"ini": 5.0, "fin": 6.6, "texto": "segunda frase", "completa": True},
             {"ini": 7.1, "fin": 8.0, "texto": "tercera frase", "completa": True}]
    segs = rs.segmentos_con_ritmo(habla, 9.0)  # pausa 3.6 s se corta; la de 0.5 s también (pasó 0.45)
    assert [(round(a, 2), round(b, 2)) for a, b in segs] == [(0.12, 1.48), (4.92, 6.68), (7.02, 8.08)]
    pausa_corta = [{"ini": 0.0, "fin": 2.0, "texto": "a", "completa": True}, {"ini": 2.2, "fin": 3.4, "texto": "b", "completa": True}]
    assert rs.segmentos_con_ritmo(pausa_corta, 4.0) == [(0.0, 3.48)]  # pausa de 0.2 s no se corta: un solo tramo
    solo = rs.segmentos_con_ritmo([{"ini": 0.2, "fin": 1.4, "texto": "una frase", "completa": True}], 3.0)
    assert solo == [(0.12, 1.48)]                # sin pausas entre frases: queda un tramo con los bordes limpios
    assert not rs.segmentos_con_ritmo([], 3.0) and not rs.segmentos_con_ritmo([{"ini": 0, "fin": 1, "texto": " "}], 3.0)


@FFMPEG
def test_linea_tiempo_con_ritmo_parte_el_clip_y_remapea(tmp_path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=1080x1920:rate=30:duration=10.0", "-t", "10.0", "-pix_fmt", "yuv420p", "-an",
                    str(tmp_path / "a.mp4")], check=True)
    sel = {"formato": "asi_compras", "gancho": "¿Pagas antes y rezas que llegue?", "promesa": "v",
           "clips": [{"archivo": "a.mp4", "foto": False, "desde": 0.0, "segundos": 10.0, "paso": "gancho", "audio": True,
                      "habla": [{"ini": 0.5, "fin": 2.0, "texto": "preguntó algo", "completa": True},
                                {"ini": 6.0, "fin": 9.0, "texto": "y mira su reacción", "completa": True}]}],
           "narracion": []}
    plan = rs.linea_tiempo(str(tmp_path), sel, "t_ritmo", CFG)
    tramos = plan["clips"]
    assert len(tramos) == 2 and tramos[0]["zoom"] is None and tramos[1]["zoom"] == rs.ZOOM_SALTO
    assert plan["total"] < 8.5  # se ahorraron ~4.5 s de silencio (de 10 s a ~5.8 s)
    for s in plan["subtitulos"]:  # cada subtítulo cae dentro de SU tramo, no cruza el corte
        dueño = [c for c in tramos if c["inicio"] - 1e-3 <= s["inicio"] < c["inicio"] + c["segundos"]]
        assert dueño and s["inicio"] + s["dur"] <= dueño[0]["inicio"] + dueño[0]["segundos"] + 0.2, s
    g = next(o for o in plan["overlays"] if o["pista"] == "gancho")
    assert g["dur"] == 2.5  # la tarjeta del gancho se lee mínimo 2,5 s, aunque el primer tramo tras el salto dure 1,66 s
