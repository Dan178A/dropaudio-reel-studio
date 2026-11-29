"""La línea de tiempo neutra, el exportador MP4, la voz en off (edge-tts simulado), el área segura y los copys.
Los tests de render se omiten sin ffmpeg."""
import os
import shutil
import subprocess
import sys
import wave

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import copys  # noqa: E402
import entrega_audio  # noqa: E402
import reel_studio as rs  # noqa: E402
import voz_tts  # noqa: E402

FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg no disponible")
CFG = {"musica": True, "voz_en_off": True, "vol_clips": 1.0, "vol_musica": 0.25, "subs_pos": "medio"}


def _mp4(dest, seg, tono=True):
    audio = f"sine=frequency=300:sample_rate=44100:duration={seg}" if tono else "anullsrc=r=44100:cl=mono"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=640x360:rate=30:duration={seg}",
                    "-f", "lavfi", "-i", audio, "-t", str(seg), "-pix_fmt", "yuv420p",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", dest], check=True)
    return dest


def _wav(dest, seg):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency=440:sample_rate=44100:duration={seg}", "-ac", "1", dest], check=True)
    return dest


def _sel():
    return {"formato": "asi_compras", "gancho": "¿Pagas antes y rezas que llegue?", "promesa": "Así compras ↓",
            "clips": [{"archivo": "a.mp4", "foto": False, "desde": 0.0, "segundos": 3.0, "paso": "gancho", "audio": True,
                       "habla": [{"ini": 0.2, "fin": 2.6, "texto": "hola esto es una prueba de subtitulos", "completa": True}]},
                      {"archivo": "b.mp4", "foto": False, "desde": 0.5, "segundos": 3.0, "paso": "1", "audio": False},
                      {"archivo": "b.mp4", "foto": False, "desde": 3.5, "segundos": 4.0, "paso": "5", "audio": False}],
            "narracion": [{"clip": 1, "en": 0.3, "texto": "Paso uno: eliges tu modelo."},
                          {"clip": 2, "en": 0.3, "texto": "Y solo entonces, pagas."}]}


@pytest.fixture
def carpeta(tmp_path):
    c = tmp_path / "videos"
    c.mkdir()
    _mp4(str(c / "a.mp4"), 4)           # horizontal: fondo desenfocado
    _mp4(str(c / "b.mp4"), 8, tono=False)
    return str(c)


def _tts_falso(texto, carpeta):
    os.makedirs(carpeta, exist_ok=True)
    return _wav(os.path.join(carpeta, f"{abs(hash(texto))}.wav"), 1.8)


@FFMPEG
def test_linea_tiempo_es_neutra_y_los_subtitulos_van_al_medio(carpeta):
    plan = rs.linea_tiempo(carpeta, _sel(), "t_plan", dict(CFG, ritmo=False), _tts_falso)  # sin ritmo: contratos neutros
    assert abs(plan["total"] - 10.0) < 1e-6
    assert [c["tipo"] for c in plan["clips"]] == ["video"] * 3
    assert plan["clips"][0]["vol"] == 1.0 and plan["clips"][1]["vol"] == 0.0  # voz real suena; clip narrado, no
    assert plan["clips"][0]["escala"] is None                                  # horizontal -> desenfoque
    recortado = rs.linea_tiempo(carpeta, _sel(), "t_plan", dict(CFG, recortar_horizontal=True, ritmo=False))
    assert recortado["clips"][0]["escala"] > 3                                 # o recorte al centro, si se pide
    assert plan["subtitulos"] and all(s["y"] == rs.Y_SUBS["medio"] for s in plan["subtitulos"])
    assert 900 < rs.y_px(rs.Y_SUBS["medio"]) < 1150
    assert [n["inicio"] for n in plan["narracion"]] == [3.3, 6.3]
    assert all(n["wav"] and n["dur_voz"] > 1.5 for n in plan["narracion"])
    assert {o["pista"] for o in plan["overlays"]} == {"gancho", "textos", "cta"}


@FFMPEG
def test_los_textos_quedan_dentro_del_area_segura(carpeta, tmp_path):
    from PIL import Image
    g = rs.SEGURA
    plan = rs.linea_tiempo(carpeta, _sel(), "t_segura", CFG)
    pngs = [o["png"] for o in plan["overlays"]]
    pngs.append(rs.png_texto("un subtitulo bastante largo para que ocupe mas de una linea en pantalla",
                             str(tmp_path / "s.png"), 1800))  # pedido fuera del área: debe subir
    for png in pngs:
        x0, y0, x1, y1 = Image.open(png).getchannel("A").point(lambda a: 255 if a > 150 else 0).getbbox()
        assert y0 >= g["y0"] - 2 and y1 <= g["y1"] + 2 and x0 >= g["x0"] - 2 and x1 <= g["x1"] + 2, png
        zona = Image.open(png).getchannel("A").crop((g["botones_x"] + 95, g["botones_y"], 1080, g["y1"]))
        assert zona.point(lambda a: 255 if a > 150 else 0).getbbox() is None, f"{png} toca los botones de Instagram"


@FFMPEG
def test_exportar_mp4_formato_instagram_master_y_ganchos(carpeta):
    sel = dict(_sel(), ganchos=["¿Miedo a que te estafen comprando online?", "¿pagas antes y rezas que llegue?"],
               copy=copys.generar(_sel()))
    logs = []
    hechos = rs.exportar_mp4(carpeta, sel, "t mp4", dict(CFG, voz_tts=False, ritmo=False), lambda k, x: logs.append((k, x)))
    assert [os.path.basename(h["archivo"]) for h in hechos] == ["t_mp4.mp4", "t_mp4_gancho-B.mp4"]  # el repetido no cuenta
    for h in hechos:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height,r_frame_rate,sample_rate",
                              "-of", "csv=p=0", h["archivo"]], capture_output=True, text=True).stdout
        assert "h264,1080,1920,30/1" in out and "aac,48000" in out
        assert abs(rs.duracion(h["archivo"]) - 10.0) < 0.15
        assert h["medidas"] and -14.6 <= h["medidas"]["lufs"] <= -13.4 and h["medidas"]["tp"] <= -1.0
    txt = open(os.path.join(carpeta, rs.CARPETA_LISTOS, "t_mp4.txt"), encoding="utf-8").read()
    assert "Comenta ASESORÍA" in txt and "B: ¿Miedo a que te estafen" in txt


@FFMPEG
def test_vista_previa_rapida_con_guia(carpeta):
    h = rs.exportar_mp4(carpeta, _sel(), "t_previa", dict(CFG, voz_tts=False), lambda *a: None, previa=True)[0]
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", h["archivo"]], capture_output=True, text=True).stdout
    assert out.strip() == "540,960" and h["medidas"] is None


@FFMPEG
def test_pista_voz_coloca_cada_toma_en_su_segundo(tmp_path):
    toma = _wav(str(tmp_path / "t.wav"), 1.0)
    sig = entrega_audio.pista_voz(4.0, None, [(2.0, toma), (3.5, toma)])
    sr = entrega_audio.SR
    assert len(sig) == 4 * sr
    assert abs(sig[:2 * sr]).max() == 0 and abs(sig[int(2.2 * sr):int(2.8 * sr)]).max() > 0.05
    assert abs(sig[int(3.6 * sr):]).max() > 0.05  # la que se pasa del final se recorta, no revienta


def test_voz_tts_cachea_y_no_revienta_si_falla(tmp_path, monkeypatch):
    llamadas = []

    def falla(texto, voz, mp3):
        llamadas.append(texto)
        raise OSError("sin internet")

    monkeypatch.setattr(voz_tts, "_generar", falla)
    assert voz_tts.sintetizar("Hola", str(tmp_path)) is None and llamadas == ["Hola"]
    assert voz_tts.sintetizar("   ", str(tmp_path)) is None and len(llamadas) == 1
    assert not [f for f in os.listdir(tmp_path) if f.endswith((".mp3", ".tmp.wav"))]
    if shutil.which("ffmpeg"):
        def genera(texto, voz, mp3):
            llamadas.append(texto)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=1.5", mp3], check=True)
        monkeypatch.setattr(voz_tts, "_generar", genera)
        a = voz_tts.sintetizar("Hola  mundo", str(tmp_path))
        b = voz_tts.sintetizar("Hola mundo", str(tmp_path))
        assert a and a == b and llamadas.count("Hola mundo") == 1
        with wave.open(a) as w:
            assert w.getframerate() == 44100 and w.getnchannels() == 1


def test_tts_apagado_o_fallido_no_tumba_el_armado(monkeypatch):
    assert rs.tts_de({}, lambda *a: None) is None
    monkeypatch.setattr(voz_tts, "sintetizar", lambda *a: None)
    logs = []
    tts = rs.tts_de({"voz_tts": True}, lambda k, x: logs.append(k))
    assert tts("uno", "x") is None and tts("dos", "x") is None and logs == ["error"]  # avisa una sola vez


def test_formato_reacciones_sin_tomas_de_pago():
    f = rs.FORMATOS["reacciones"]
    assert "reacciones" in rs.ORDEN_FORMATOS and set(rs.NARR_REGLAS["reacciones"]) >= set(f["pasos"])
    assert "pago" not in f["nucleo"] + f["apoyo"] + [t for _, ts in f["reglas"] for t in ts]
    assert len(f["ganchos"]) == 4


def test_ganchos_de_prueba_sin_vacios_ni_repetidos():
    assert rs.ganchos_de({"gancho": "Uno", "ganchos": ["uno", " ", "Dos", "Dos", "Tres"]}) == ["Dos", "Tres"]


def test_copy_sigue_las_reglas_de_marca():
    sel = dict(_sel(), formato="unboxing", producto="KZ EDX Pro X", gancho="¿Original o réplica?")
    c = copys.generar(sel, [{"nombre": "KZ EDX Pro X", "precio": 13.0}])
    lineas = c["caption"].split("\n")
    assert lineas[0] == "¿Original o réplica?"            # primera línea: la pregunta, no el producto
    assert "🎧 KZ EDX Pro X · $13" in lineas and copys.CTA in lineas and lineas[-1] == copys.HASHTAGS
    assert len(copys.HASHTAGS.split()) == 5 and "EDX Pro X" in c["comentario"]
    sin_precio = copys.generar(dict(sel, producto="Modelo raro"), [])
    assert "$" not in sin_precio["caption"]                # sin precio en el catálogo no se inventa


def test_copy_con_modelo_solo_acepta_una_frase_limpia():
    sel = _sel()
    buena = copys.generar(sel, [], escribir=lambda p: ' "Te mostramos cómo llega tu pedido y cómo lo pruebas."  ')
    assert buena["caption"].split("\n")[1] == "Te mostramos cómo llega tu pedido y cómo lo pruebas."
    for mala in ("Llama al 04221609357 ya mismo que se acaban", "Solo $13 #oferta para ti hoy mismo", "", None):
        assert copys.generar(sel, [], escribir=lambda p, m=mala: m)["caption"].split("\n")[1] == copys.SEGUNDA["asi_compras"]

    def revienta(p):
        raise TimeoutError
    assert copys.generar(sel, [], escribir=revienta)["caption"].split("\n")[1] == copys.SEGUNDA["asi_compras"]


@FFMPEG
def test_subtitulo_baja_bajo_la_tarjeta_del_cta_y_todo_queda_en_el_area_segura(carpeta, tmp_path):
    sel = _sel()
    sel["clips"][2] = dict(sel["clips"][2], audio=True, habla=[{"ini": 0.5, "fin": 3.5, "texto": "primero lo pruebas", "completa": True}])
    sel["narracion"] = sel["narracion"][:1]
    plan = rs.linea_tiempo(carpeta, sel, "t_cta", CFG)
    cta = next(o for o in plan["overlays"] if o["pista"] == "cta")
    con_cta = [s for s in plan["subtitulos"] if s["inicio"] + s["dur"] > cta["inicio"]]
    assert con_cta and all(s["y"] == rs.Y_SUB_CON_CTA for s in con_cta)
    assert plan["subtitulos"][0]["y"] == rs.Y_SUBS["medio"]      # lejos del CTA sigue al medio
    from PIL import Image
    g = rs.SEGURA
    cajas = [Image.open(o["png"]).getchannel("A").point(lambda a: 255 if a > 200 else 0).getbbox() for o in plan["overlays"]]
    cajas.append(Image.open(rs.png_texto("un subtitulo bien largo que se parte en varias lineas para probar el borde",
                                         str(tmp_path / "s.png"), rs.y_px(rs.Y_SUB_CON_CTA))).getchannel("A").getbbox())
    cajas.append(Image.open(rs.png_texto("abajo del todo", str(tmp_path / "b.png"), 1900)).getchannel("A").getbbox())
    for x0, y0, x1, y1 in cajas:   # nada bajo el buscador, ni tras el caption, ni en la columna de botones
        assert x0 >= g["x0"] and x1 <= g["x1"] and y0 >= g["y0"] and y1 <= g["y1"]
        assert x1 <= g["botones_x"] or y1 <= g["botones_y"]
    tarjeta = cajas[[o["pista"] for o in plan["overlays"]].index("cta")]
    assert tarjeta[3] < rs.y_px(rs.Y_SUB_CON_CTA) - 60           # el subtítulo cabe debajo de la tarjeta
