"""El análisis no falla en silencio: el error real de Ollama se ve, los modelos se comprueban antes de gastar
minutos en el lote y un archivo fallido no se anuncia como «Listo». Caso real (5/12/2026, lote de 26 archivos):
nimble:latest quedó en un formato que Ollama 0.40 ya no admite y los 26 archivos fallaron uno a uno con
«HTTP Error 400: Bad Request», durante 7 minutos, y el total final dijo «Análisis listo: 0 archivos».
Sin red y sin Ollama: las respuestas se simulan."""
import io
import json
import os
import sys
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import reel_studio as rs  # noqa: E402
import studio_web  # noqa: E402

CFG = {"vision": "gemma3:4b", "jev": "nimble:latest", "whisper": "small", "paso": 3.0, "catalogo": []}
FORMATO_VIEJO = ("'nimble:latest' was downloaded in a format that is no longer supported. "
                 "To re-download, run 'ollama pull nimble:latest'")


def _http_error(codigo=400, error=FORMATO_VIEJO):
    raw = json.dumps({"error": error}).encode()
    return urllib.error.HTTPError("http://localhost:11434/v1/systemone", codigo, "Bad Request", {}, io.BytesIO(raw))


def _responder(respuestas):
    """respuestas: {sufijo de la ruta: valor o excepción a lanzar}."""
    def fake(req, timeout=600):
        for sufijo, val in respuestas.items():
            if req.full_url.endswith(sufijo):
                if isinstance(val, Exception):
                    raise val
                return io.BytesIO(json.dumps(val).encode())
        raise AssertionError(f"llamada inesperada a {req.full_url}")
    return fake


def test_el_error_de_ollama_trae_el_motivo_real(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", _responder({"/v1/systemone": _http_error()}))
    with pytest.raises(urllib.error.HTTPError) as e:  # sigue siendo HTTPError: quien lo atrapaba por tipo lo sigue atrapando
        rs.ollama("/v1/systemone", {})
    assert isinstance(e.value, rs.ErrorOllama)
    assert "format that is no longer supported" in str(e.value)


@pytest.mark.parametrize("fallo, modelo, esperado", [
    (FORMATO_VIEJO, "nimble:latest", "ollama pull nimble:latest"),
    ('model "qwen3:8b" not found', "qwen3:8b", "no está descargado"),
    ('model "gemma3:4b" is not a llama.cpp decision model', "gemma3:4b", "modelo de decisiones"),
])
def test_motivo_dice_como_se_arregla(fallo, modelo, esperado):
    assert esperado in rs.motivo_ollama(_http_error(400, fallo), modelo)
    assert "404" in rs.motivo_ollama(_http_error(404, "otra cosa"), "x")  # sin traducción: el código y el texto de Ollama


def test_motivo_sin_conexion():
    assert "no se pudo conectar" in rs.motivo_ollama(urllib.error.URLError(ConnectionRefusedError()), "x")
    assert "no respondió a tiempo" in rs.motivo_ollama(urllib.error.URLError(TimeoutError()), "x")


def test_comprueba_el_modelo_de_decisiones_antes_del_lote(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", _responder({"/v1/systemone": _http_error()}))
    with pytest.raises(RuntimeError) as e:
        rs.comprobar_modelos(CFG)
    assert "nimble:latest" in str(e.value) and "ollama pull nimble:latest" in str(e.value)


def test_comprueba_la_vision(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", _responder({
        "/v1/systemone": {"answers": {"usable": {"noul": 0.9}}},
        "/api/generate": urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b'{"error":"model \\"gemma3:4b\\" not found"}'))}))
    with pytest.raises(RuntimeError) as e:
        rs.comprobar_modelos(CFG)
    assert "gemma3:4b" in str(e.value) and "no está descargado" in str(e.value)


def test_comprobacion_en_verde(monkeypatch):
    rutas = []

    def fake(req, timeout=600):
        rutas.append(req.full_url.rsplit("/", 2)[-2])
        cuerpo = {"answers": {"usable": {"noul": 0.9}}} if req.full_url.endswith("systemone") else {"response": "un cuadrado gris"}
        return io.BytesIO(json.dumps(cuerpo).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    rs.comprobar_modelos(CFG)
    assert rutas == ["v1", "api"]


def test_analizar_no_gasta_el_lote_si_un_modelo_no_responde(tmp_path, monkeypatch):
    (tmp_path / "a.mp4").write_bytes(b"x")
    monkeypatch.setattr(rs, "duracion", lambda p: (_ for _ in ()).throw(AssertionError("no debería llegar a leer el video")))
    monkeypatch.setattr(urllib.request, "urlopen", _responder({"/v1/systemone": _http_error()}))
    with pytest.raises(RuntimeError):
        rs.analizar(str(tmp_path), CFG, lambda *a: None)
    assert not (tmp_path / "analisis.json").exists()


def test_un_archivo_fallido_no_se_anuncia_como_listo(tmp_path, monkeypatch):
    (tmp_path / "a.mp4").write_bytes(b"x")
    monkeypatch.setattr(rs, "comprobar_modelos", lambda cfg: None)
    monkeypatch.setattr(rs, "duracion", lambda p: (_ for _ in ()).throw(RuntimeError("ffprobe no pudo abrir el archivo")))
    logs = []
    assert rs.analizar(str(tmp_path), CFG, lambda tipo, x: logs.append((tipo, x)), rehacer=True) == {}
    estados = [x for tipo, x in logs if tipo == "estado"]
    assert any("No se pudo analizar a.mp4" in x for x in estados)
    assert not any(x.startswith("Listo a.mp4") for x in estados)
    assert any(tipo == "error" and "ffprobe" in x for tipo, x in logs)


def test_lo_ya_analizado_se_conserva_cuando_falla_uno(tmp_path, monkeypatch):
    (tmp_path / "a.mp4").write_bytes(b"x")
    (tmp_path / "b.mp4").write_bytes(b"x")
    previo = {"viejo.mp4": {"archivo": "viejo.mp4", "foto": False, "dur": 2.0, "habla": [], "tomas": []}}
    (tmp_path / "analisis.json").write_text(json.dumps(previo), encoding="utf-8")
    monkeypatch.setattr(rs, "comprobar_modelos", lambda cfg: None)
    monkeypatch.setattr(rs, "duracion", lambda p: (_ for _ in ()).throw(RuntimeError("sin ffmpeg")))
    logs = []
    assert rs.analizar(str(tmp_path), CFG, lambda tipo, x: logs.append((tipo, x))) == previo
    assert any(tipo == "error" and "a.mp4" in x for tipo, x in logs)


# ---------------------------------------------------------------- lo que salió del lote del 5/12/2026
def _p(ini, fin, texto):
    return {"ini": ini, "fin": fin, "texto": texto}


def test_las_frases_se_cortan_donde_el_hablante_cierra():
    palabras = [_p(0.0, 0.4, "Hola,"), _p(0.4, 0.8, "muy"), _p(0.8, 1.3, "buenas."),
                 _p(3.0, 3.4, "Se"), _p(3.4, 3.7, "escucha"), _p(3.7, 4.1, "bien,"),
                 _p(4.4, 4.6, "el"), _p(4.6, 5.0, "micrófono"), _p(5.0, 5.7, "funciona?")]
    frases = rs.frases_de_palabras(palabras)
    assert [(f["ini"], f["fin"], f["texto"]) for f in frases] == [
        (0.0, 1.3, "Hola, muy buenas."), (3.0, 4.1, "Se escucha bien,"), (4.4, 5.7, "el micrófono funciona?")]


def test_una_frase_corta_sin_pausa_se_pega_a_la_anterior():
    frases = rs.frases_de_palabras([_p(0.0, 1.0, "Vale."), _p(1.05, 1.2, "Sí."), _p(1.2, 2.0, "lo"), _p(2.0, 2.4, "pruebo.")])
    assert [x["texto"] for x in frases] == ["Vale. Sí.", "lo pruebo."]
    # con pausa de verdad la frase corta se queda sola y es un punto de corte
    assert [x["texto"] for x in rs.frases_de_palabras([_p(0.0, 1.0, "Vale."), _p(1.6, 1.75, "No.")])] == ["Vale.", "No."]


def test_lo_que_whisper_inventa_sobre_un_silencio_no_entra_en_el_guion():
    assert rs._ALUCINACION.search("del... Subtítulos por la comunidad de Amara.org")
    assert rs._ALUCINACION.search("Subtítulos realizados por la comunidad de Amara.org")
    assert not rs._ALUCINACION.search("Subtítulos en el teléfono cuando conectas el DAC")
    assert rs._ALUCINACION.search("¡Suscríbete!") and not rs._ALUCINACION.search("Suscríbete a DropAudio y prueba")


# ---------------------------------------------------------------- transcripción
class _W:
    def __init__(self, start, end, word):
        self.start, self.end, self.word = start, end, word


class _Seg:
    def __init__(self, *palabras):
        self.words = [_W(*p) for p in palabras]


class _ModeloFalso:
    """Un Whisper de mentira: devuelve una lista de palabras (o falla, para probar el relevo a CPU)."""

    def __init__(self, palabras=None, falla=False):
        self.palabras, self.falla, self.llamadas = palabras or [], falla, 0

    def transcribe(self, x, **kw):
        self.llamadas += 1
        if self.falla:
            raise RuntimeError("CUDA out of memory")
        return iter([_Seg(*self.palabras)]), None


def _relevo_whisper(monkeypatch, cuda, cpu):
    monkeypatch.setattr(rs, "_whisper", {("cuda", "tiny"): cuda, ("cpu", "tiny"): cpu})
    monkeypatch.setattr(rs, "_SIN_CUDA", [])


def test_whisper_usa_la_tarjeta_grafica_si_responde(monkeypatch):
    ok = _ModeloFalso([(0.5, 0.9, " Hola,"), (0.9, 1.4, " ¿qué"), (1.4, 1.8, " tal?")])
    cpu = _ModeloFalso([(0.5, 0.9, " otra"), (0.9, 1.2, " cosa.")])
    _relevo_whisper(monkeypatch, ok, cpu)
    segs = rs._pasar_whisper(None, "tiny", "", vad=True)
    assert [(p["ini"], p["fin"], p["texto"]) for p in rs._palabras_de(segs)] == [(0.5, 0.9, "Hola,"), (0.9, 1.4, "¿qué"), (1.4, 1.8, "tal?")]
    assert ok.llamadas == 1 and cpu.llamadas == 0


def test_si_la_tarjeta_falla_whisper_pasa_al_procesador_y_no_lo_vuelve_a_intentar(monkeypatch):
    cuda, cpu = _ModeloFalso(falla=True), _ModeloFalso([(0.0, 0.6, " Vale.")])
    _relevo_whisper(monkeypatch, cuda, cpu)
    for _ in range(2):  # dos audios: la tarjeta solo se intenta una vez
        assert len(rs._pasar_whisper(None, "tiny", "", vad=True)) == 1
    assert cuda.llamadas == 1 and cpu.llamadas == 2 and rs._SIN_CUDA


def test_una_palabra_partida_en_dos_trozos_se_une():
    segs = [_Seg((0.0, 0.3, " cas"), (0.3, 0.6, "tor"))]
    assert rs._palabras_de(segs) == [{"ini": 0.0, "fin": 0.6, "texto": "castor"}]


def test_lo_que_whisper_oye_mal_se_corrige_en_los_subtitulos():
    assert rs.corregir("Lo bueno de los casetes es que tienen switches.") == "Lo bueno de los Castor es que tienen switches."
    assert rs.corregir("Son tus primeros casetas Pro Bass.") == "Son tus primeros Castor Pro Bass."
    assert rs.corregir("Aquí es Chiquitrop Audio. Bueno.") == "Aquí es DropAudio. Bueno."
    assert rs.corregir("En una caseta de la calle") == "En una caseta de la calle"   # palabra normal: no se toca
    # lote 4: «¿Tienes Hightech de audio o tienes Tipo C?» era «jack de audio»
    assert rs.corregir("¿Tienes Hightech de audio o tienes Tipo C?") == "¿Tienes jack de audio o tienes Tipo C?"
    assert rs.corregir("ProHarm o ProBass.") == "Pro Harman o ProBass."
    palabras = [_p(0.0, 0.8, "Lo"), _p(0.8, 1.2, "bueno"), _p(1.2, 1.5, "de"), _p(1.5, 2.0, "los"), _p(2.0, 2.6, "casetas.")]
    assert rs.frases_de_palabras(palabras)[0]["texto"] == "Lo bueno de los Castor."
    d = {"dur": 20.0, "habla": [{"ini": 1.0, "fin": 3.0, "texto": "Lo bueno de los casetas."}]}
    assert rs.habla_del_clip(d, 1.0, 3.0)[0]["texto"] == "Lo bueno de los Castor."


def test_una_groseria_suelta_no_se_escribe_en_el_subtitulo():
    # caso real (reel «Review 1» del lote 3): «…con el pedo de que coño, que tengo que botar un audífono completo.»
    assert rs.corregir("que coño, que tengo que botar") == "que que tengo que botar"
    assert rs.corregir("No tienes que estar con el pedo") == "No tienes que estar con el pedo"   # no es grosería
    assert rs.corregir("Un cono de goma para el empaque") == "Un cono de goma para el empaque"   # palabra normal


def test_el_texto_de_una_escena_largo_se_queda_con_la_ultima_frase_completa():
    import escenas
    assert escenas._recortar("Primero lo pruebas, después pagas. Te asesoramos gratis", 50) == \
        "Primero lo pruebas, después pagas."
    assert escenas._recortar("Audífonos KZ originales, entrega en moto y 7 días de garantía", 50) == \
        "Audífonos KZ originales, entrega en moto"


def test_al_cambiar_el_modelo_de_transcripcion_se_vuelve_a_transcribir_lo_analizado(tmp_path, monkeypatch):
    (tmp_path / "a.mp4").write_bytes(b"x"); (tmp_path / "b.mp4").write_bytes(b"x"); (tmp_path / "f.jpg").write_bytes(b"x")
    viejo = {"archivo": "a.mp4", "foto": False, "dur": 9.0, "habla": [], "palabras": [], "tomas": [], "modelos": {"whisper": "small"}}
    nuevo = {"archivo": "b.mp4", "foto": False, "dur": 9.0, "habla": [{"ini": 0.0, "fin": 1.0, "texto": "Ya."}], "palabras": [],
             "tomas": [], "modelos": {"whisper": "medium"}}
    foto = {"archivo": "f.jpg", "foto": True, "dur": 4.0, "habla": [], "tomas": []}
    datos = {"a.mp4": viejo, "b.mp4": nuevo, "f.jpg": foto}
    llamada = []
    monkeypatch.setattr(rs, "transcribir", lambda path, tam, pista="": (llamada.append((path[-5:], tam, pista)),
                                                                       {"habla": [{"ini": 1.0, "fin": 2.5, "texto": "Se oye bien."}], "palabras": []})[1])
    logs = []
    salida = str(tmp_path / "analisis.json")
    rs.actualizar_habla(datos, {"whisper": "medium", "catalogo": []}, str(tmp_path), ["a.mp4", "b.mp4", "f.jpg"],
                        lambda t, x: logs.append((t, x)), salida)
    assert llamada == [("a.mp4", "medium", "")]           # solo el que tenía el modelo viejo (la foto no se transcribe)
    assert viejo["habla"][0]["texto"] == "Se oye bien." and viejo["modelos"]["whisper"] == "medium"
    assert json.load(open(salida, encoding="utf-8"))["a.mp4"]["habla"][0]["texto"] == "Se oye bien."


def test_el_texto_de_una_escena_se_recorta_sin_partir_palabras():
    """En el primer video del lote el cierre decía «Te asesoramos g»: 55 letras recortadas a 50 por letra."""
    import escenas
    assert escenas._recortar("Primero lo pruebas, después pagas. Te asesoramos gratis", 50) == \
        "Primero lo pruebas, después pagas."   # se queda la última frase completa
    assert escenas._recortar("Un solo palabrasisimaslarguisimaquenocabenenlaescena", 50) == "Un solo"
    assert escenas._recortar("Lo pruebas antes de pagar", 50) == "Lo pruebas antes de pagar"   # cabe entero
    assert escenas._recortar("Audífonos KZ originales, entrega en moto y 7 días de garantía", 50) == \
        "Audífonos KZ originales, entrega en moto"   # la cola «y 7 días» quedó a medias: mejor sin ella
    assert escenas.validar_escena("cta", {"linea": "Primero lo pruebas, después pagas. Te asesoramos gratis"}, [])["linea"] \
        == "Primero lo pruebas, después pagas."


def test_el_gancho_no_lleva_comillas_ni_cierres_colgando():
    assert rs.sin_comillas("«¿Me estás vendiendo algo mejor?»…") == "¿Me estás vendiendo algo mejor?…"
    assert rs.sin_comillas("  Preguntó si servían para gaming… y mira su reacción ") == "Preguntó si servían para gaming… y mira su reacción"
    assert rs.sin_comillas("") == "" and rs.sin_comillas(None) == ""


def test_dos_clips_que_se_pisan_del_mismo_archivo_se_avisan():
    sel = {"formato": "reacciones", "objetivo": 35, "gancho": "Preguntó si servían para gaming…",
           "clips": [{"archivo": "a.mp4", "foto": False, "desde": 2.3, "hasta": 8.3, "paso": "1", "audio": True, "habla": []},
                     {"archivo": "a.mp4", "foto": False, "desde": 5.3, "hasta": 11.3, "paso": "2", "audio": True, "habla": []},
                     {"archivo": "a.mp4", "foto": False, "desde": 30.0, "hasta": 34.0, "paso": "3", "audio": True, "habla": []}]}
    datos = {"a.mp4": {"archivo": "a.mp4", "foto": False, "dur": 60.0, "tomas": [], "habla": []}}
    sel = rs.validar(sel, datos)
    probs, _ = rs.chequeos(sel, datos)
    assert not any("repite" in p for p in probs)   # al validar, el segundo clip empieza donde terminó el primero
    assert [(c["desde"], c["segundos"]) for c in sel["clips"]] == [(2.3, 6.0), (8.3, 3.0), (30.0, 4.0)]


def test_un_clip_que_queda_dentro_de_otro_se_quita():
    sel = {"formato": "reacciones", "objetivo": 35, "gancho": "Preguntó si servían para gaming…",
           "clips": [{"archivo": "a.mp4", "foto": False, "desde": 20.0, "hasta": 26.0, "paso": "1", "audio": True, "habla": []},
                     {"archivo": "a.mp4", "foto": False, "desde": 21.0, "hasta": 25.0, "paso": "2", "audio": True, "habla": []},
                     {"archivo": "a.mp4", "foto": False, "desde": 40.0, "hasta": 44.0, "paso": "3", "audio": True, "habla": []}]}
    sel = rs.validar(sel, {"a.mp4": {"archivo": "a.mp4", "foto": False, "dur": 60.0, "tomas": [], "habla": []}})
    assert [c["desde"] for c in sel["clips"]] == [20.0, 40.0]


def test_un_tipo_sin_decidir_se_resuelve_por_lo_que_nombra_la_descripcion():
    assert rs.tipo_de_apoyo("Se ve una persona montando una motocicleta con su casco.", "otro") == "entrega_moto"
    assert rs.tipo_de_apoyo("Una calle con un edificio al fondo y sombras.", "otro") == "otro"
    assert rs.tipo_de_apoyo("Un hombre junto a una moto.", "persona") == "persona"   # lo que el modelo sí decidió manda


def test_el_plan_reparte_el_material_y_reacciones_escoge_primero():
    def archivo(nombre, tipo, n):
        return {"archivo": nombre, "foto": False, "dur": n * 3.0, "habla": [],
                "tomas": [{"inicio": i * 3, "dur": 3.0, "tipo": tipo, "usable": 0.9, "interes": 0.6} for i in range(n)]}
    a, b = archivo("a.mp4", "entrega_moto", 15), archivo("b.mp4", "prueba_sonido", 12)
    planes, _ = rs.planear_serie({"a.mp4": a, "b.mp4": b}, 0.5, ["entregas", "reacciones"], 2, objetivo=35)
    assert [p["formato"] for p in planes] == ["reacciones", "reacciones"]   # aunque en la lista vaya después, escoge primero
    assert [p["archivos"] for p in planes] == [["a.mp4"], ["b.mp4"]]        # y cada archivo va a un solo reel


def test_un_archivo_largo_cuenta_para_todos_sus_tipos_fuertes():
    tomas = [{"inicio": i * 3, "dur": 3.0, "tipo": t, "usable": 0.9, "interes": 0.6}
             for i, t in enumerate(["otro"] * 10 + ["prueba_sonido"] * 8)]
    planes, _ = rs.planear_serie({"a.mp4": {"archivo": "a.mp4", "foto": False, "dur": 60.0, "habla": [], "tomas": tomas}},
                                 0.5, ["reacciones"], 1, objetivo=35)
    assert planes and planes[0]["archivos"] == ["a.mp4"]   # el tipo principal es «otro», pero trae tomas del cliente probando


def test_pista_de_whisper_con_los_nombres_del_catalogo():
    pista = rs.pista_whisper([{"nombre": "KZ Castor Pro (Bass)"}, {"nombre": "KZ EDX Pro X"}, {"nombre": "KZ Castor Pro (Harman)"},
                             {"nombre": "Intercomunicador Y12 Pro"}])
    assert "DropAudio CCS" in pista and "Castor Pro" in pista and "EDX Pro X" in pista and "Intercomunicador Y12 Pro" in pista
    assert pista.count("Castor Pro") == 1 and ", KZ " not in pista   # el prefijo se quita; «KZ» solo sale una vez, en la frase inicial
    assert rs.pista_whisper([]) == "" and rs.pista_whisper(None) == ""


def test_el_usable_se_corrige_con_lo_medido():
    bien = {"luz": 120.0, "oscura": 0.05, "quemada": 0.01, "nitidez": 300.0}
    assert rs.usable_medida(0.01, bien, 400.0) == 0.6        # el modelo la descartó por la descripción; el fotograma está bien
    assert rs.usable_medida(0.9, bien, 400.0) == 0.9
    assert rs.usable_medida(0.01, dict(bien, nitidez=10.0), 400.0) == 0.01   # de las más borrosas del archivo
    assert rs.usable_medida(0.9, dict(bien, luz=250.0), 400.0) == 0.1       # quemada
    assert rs.usable_medida(0.9, dict(bien, luz=22.0), 400.0) == 0.25      # muy oscura
    assert rs.usable_medida(0.9, dict(bien, oscura=0.7), 400.0) == 0.25


def test_la_calidad_se_mide_en_el_fotograma(tmp_path):
    from PIL import Image
    negro, blanco = str(tmp_path / "n.png"), str(tmp_path / "b.png")
    Image.new("L", (64, 64), 0).save(negro)
    Image.new("RGB", (64, 64), (255, 255, 255)).save(blanco)
    oscuro, quemado = rs.calidad_fotograma(negro), rs.calidad_fotograma(blanco)
    assert oscuro["luz"] == 0.0 and oscuro["oscura"] == 1.0 and quemado["luz"] == 255.0 and quemado["quemada"] == 1.0
    assert set(quemado) == {"luz", "oscura", "quemada", "nitidez"}


@pytest.mark.parametrize("palabras, desde, esperado", [
    ([_p(0.0, 0.5, "Hola,"), _p(0.5, 0.9, "muy"), _p(0.9, 1.4, "buenas."), _p(1.4, 2.0, "¿Cómo"), _p(2.0, 2.3, "están?"),
      _p(2.3, 2.5, "Aquí"), _p(2.5, 2.6, "el"), _p(2.6, 3.0, "chico"), _p(3.0, 3.2, "de"), _p(3.2, 3.6, "DropAudio."),
      _p(4.0, 4.5, "Hoy"), _p(4.5, 5.2, "hay"), _p(5.2, 5.9, "entregas."), _p(5.9, 6.4, "Mira."), _p(6.4, 7.0, "esta."),
      _p(7.0, 7.6, "toma.")], 2.45, 4.0),   # saluda, se presenta: el clip empieza en «Hoy»
    ([_p(0.0, 0.4, "Bueno,"), _p(0.4, 0.9, "ya"), _p(0.9, 1.5, "estamos"), _p(1.5, 2.2, "entregando."), _p(2.2, 2.8, "Mira."),
      _p(2.8, 3.5, "esto."), _p(3.5, 4.0, "Va.")], 0.0, 0.4),   # muletilla
    ([_p(0.0, 0.4, "Un"), _p(0.4, 0.9, "cliente"), _p(0.9, 1.5, "preguntó."), _p(1.5, 2.0, "Mira."), _p(2.0, 2.6, "su"),
      _p(2.6, 3.2, "reacción.")], 0.0, 0.0),   # «un cliente…» no es un saludo
    ([_p(0.0, 0.5, "Hola,"), _p(0.5, 1.0, "¿cómo"), _p(1.0, 1.4, "están?")], 0.0, 0.0),   # todo es saludo: no queda nada que recortar
])
def test_el_clip_no_empieza_con_saludo_ni_presentacion(palabras, desde, esperado):
    d = {"dur": 20.0, "habla": rs.frases_de_palabras(palabras), "palabras": palabras}
    assert rs.sin_cortar_frases(d, desde, min(desde + 9.0, 20.0))[0] == pytest.approx(esperado)


def test_sin_tiempos_por_palabra_no_se_recorta_el_saludo():
    d = {"dur": 20.0, "habla": [{"ini": 0.0, "fin": 3.0, "texto": "Hola, muy buenas. Hoy hay entregas."}]}
    assert rs.sin_cortar_frases(d, 1.0, 9.0)[0] == 0.0


def test_sin_analisis_el_mensaje_final_no_dice_listo(monkeypatch):
    monkeypatch.setattr(studio_web.core, "analizar", lambda *a, **k: {})
    monkeypatch.setattr(studio_web, "lista_archivos", lambda: [{"archivo": "a.mp4", "foto": False}])
    with pytest.raises(RuntimeError) as e:
        studio_web.t_analizar()
    assert "1 con error" in str(e.value) and "Listo" not in str(e.value)


def test_con_archivos_fallidos_el_mensaje_final_lo_dice(monkeypatch):
    monkeypatch.setattr(studio_web.core, "analizar", lambda *a, **k: {"b.mp4": {"tomas": [{}] * 3}})
    monkeypatch.setattr(studio_web, "lista_archivos", lambda: [{"archivo": "a.mp4", "foto": False},
                                                             {"archivo": "b.mp4", "foto": False}])
    msg = studio_web.t_analizar()
    assert "1 archivos y 3 tomas" in msg and "1 sin analizar por error" in msg


def _analizar_simulado(tmp_path, monkeypatch, huellas=None, habla=None):
    """Un video de 9 s (3 tomas de 3 s) con la visión y las decisiones simuladas: devuelve lo que se llamó y lo que salió."""
    (tmp_path / "a.mp4").write_bytes(b"x")
    llamadas = []
    monkeypatch.setattr(rs, "comprobar_modelos", lambda cfg: None)
    monkeypatch.setattr(rs, "duracion", lambda p: 9.0)
    monkeypatch.setattr(rs, "transcribir", lambda path, tam, pista="": {"habla": habla or [], "palabras": []})
    monkeypatch.setattr(rs, "describir", lambda img, modelo, pista="": (llamadas.append("vision"), "persona con casco")[1])
    monkeypatch.setattr(rs, "decidir", lambda desc, dicho, modelo: (llamadas.append("jev"),
                                                                    {"usable": 0.9, "tipo": "persona", "interes": 0.5})[1])
    from PIL import Image
    monkeypatch.setattr(rs, "fotograma", lambda path, t, dest: (Image.new("RGB", (64, 64), (int(t * 10) + 60, 0, 0)).save(dest), dest)[1])
    if huellas:  # todas iguales: cada toma repite a la anterior
        monkeypatch.setattr(rs, "huella", lambda img: huellas)
    logs = []
    datos = rs.analizar(str(tmp_path), CFG, lambda tipo, x: logs.append((tipo, x)), rehacer=True)
    return datos, llamadas, logs


def test_toda_la_vision_va_antes_que_las_decisiones_de_cada_archivo(tmp_path, monkeypatch):
    """Alternar los dos modelos toma a toma hace que Ollama los recargue en cada cambio; se pide en dos bloques."""
    datos, llamadas, _ = _analizar_simulado(tmp_path, monkeypatch)
    assert len(datos["a.mp4"]["tomas"]) == 3
    assert max(i for i, x in enumerate(llamadas) if x == "vision") < min(i for i, x in enumerate(llamadas) if x == "jev")
    assert llamadas.count("vision") == llamadas.count("jev") == 3


def test_una_toma_repetida_no_gasta_vision_ni_decision_si_no_se_dijo_otra_cosa(tmp_path, monkeypatch):
    datos, llamadas, logs = _analizar_simulado(tmp_path, monkeypatch, huellas=[10] * 576)
    assert llamadas == ["vision", "jev"]
    assert all(t["repetida"] for t in datos["a.mp4"]["tomas"][1:])
    assert any("Se saltaron 2 fotogramas repetidos" in x for _, x in logs)


def test_una_toma_repetida_con_otro_habla_se_decide_de_nuevo(tmp_path, monkeypatch):
    _, llamadas, _ = _analizar_simulado(tmp_path, monkeypatch, huellas=[10] * 576,
                                        habla=[{"ini": 0.5, "fin": 1.0, "texto": "hola"}, {"ini": 4.0, "fin": 5.0, "texto": "chao"}])
    assert llamadas == ["vision", "jev", "jev", "jev"]


def test_un_formato_nuevo_entra_activado_una_sola_vez(monkeypatch):
    monkeypatch.setitem(studio_web.CFG, "formatos", ["unboxing", "review"])
    monkeypatch.setitem(studio_web.CFG, "formatos_vistos", False)
    assert studio_web.activar_formatos_nuevos() == len(studio_web.FORMATOS_NUEVOS)
    assert "reacciones" in studio_web.CFG["formatos"]
    studio_web.CFG["formatos"].remove("reacciones")  # Daniel lo apagó en la interfaz: no vuelve a colarse
    assert studio_web.activar_formatos_nuevos() == 0
    assert "reacciones" not in studio_web.CFG["formatos"]
