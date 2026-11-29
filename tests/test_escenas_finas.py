"""El ciclo fino de la CLI de HyperFrames en las escenas: check antes del render, fail-soft del chequeo,
y el Studio (editor fino) con URL viva. Los comandos reales no corren: _ejecutar se simula."""
import subprocess
import os
import sys

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import escenas  # noqa: E402


def _fingir_hf(secuencia, log=None):
    """Sustituye escenas._ejecutar: `secuencia` decide (rc, texto) según el subcomando, y el render escribe su salida."""
    def falso(cmd, cwd, timeout):
        sub = next((a for a in cmd if a in ("check", "render", "preview")), "")
        if sub == "check":
            return secuencia["check"]
        if sub == "render":
            salir = cmd[cmd.index("--output") + 1]
            with open(salir, "wb") as f:
                f.write(b"mp4 de mentira")
            return secuencia["render"]
        return secuencia["preview"]
    return falso


@pytest.fixture
def sin_navegador(monkeypatch, tmp_path):
    monkeypatch.setattr(escenas, "_url_viva", lambda url, *a, **k: True)
    return tmp_path


def test_check_acepta_una_escena_sana(monkeypatch):
    monkeypatch.setattr(escenas, "_ejecutar", _fingir_hf({"check": (0, "")}))
    assert escenas.check("cta", {}, 4.0) == (True, "")


def test_check_rechaza_hallazgos_persistentes(monkeypatch):
    salida = '{"findings": [{"message": "overflow en el bloque 2"}, {"message": "contraste 3.1:1"}]}'
    monkeypatch.setattr(escenas, "_ejecutar", _fingir_hf({"check": (1, salida)}))
    ok, resumen = escenas.check("cta", {}, 4.0)
    assert not ok and "overflow" in resumen


def test_check_es_fail_soft_cuando_no_puede_correr(monkeypatch):
    avisos = []
    monkeypatch.setattr(escenas, "_ejecutar", lambda cmd, cwd, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, timeout)))
    assert escenas.check("cta", {}, 4.0, log=lambda k, m: avisos.append(m))[0] is True
    monkeypatch.setattr(escenas, "_ejecutar", lambda cmd, cwd, timeout: (_ for _ in ()).throw(RuntimeError("sin npx")))
    assert escenas.check("cta", {}, 4.0)[0] is True
    assert avisos and "se renderiza sin él" in avisos[0]


def test_render_corre_el_chequeo_antes_de_gastar_el_render(monkeypatch, tmp_path):
    secuencia = {"check": (1, '{"findings": [{"message": "texto fuera del área"}]}'), "render": (0, "")}
    monkeypatch.setattr(escenas, "_ejecutar", _fingir_hf(secuencia))
    with pytest.raises(RuntimeError, match="chequeo"):
        escenas.render("cta", {}, str(tmp_path), dur=4.0)
    assert not os.listdir(tmp_path)  # el render ni empezó
    secuencia["check"] = (0, "")
    destino = escenas.render("cta", {}, str(tmp_path), dur=4.0)
    assert os.path.isfile(destino) and os.path.getsize(destino) > 0
    # y con la caché caliente, ya ni chequeo ni render: el archivo sale tal cual
    caliente = os.path.getmtime(destino)
    otra = escenas.render("cta", {}, str(tmp_path), dur=4.0)
    assert otra == destino and os.path.getmtime(destino) == caliente


def test_abrir_studio_devuelve_la_url_viva(monkeypatch, sin_navegador):
    salida = "Studio corriendo en http://127.0.0.1:58123/#project/cta\n"
    monkeypatch.setattr(escenas, "_ejecutar", _fingir_hf({"preview": (0, salida)}))
    url = escenas.abrir_studio("cta", {}, 4.0)
    assert url.startswith("http://127.0.0.1:") and "#project/cta" in url


def test_abrir_studio_avisa_si_no_hay_url_ni_levanta(monkeypatch, sin_navegador):
    monkeypatch.setattr(escenas, "_ejecutar", _fingir_hf({"preview": (0, "sin url aqui")}))
    with pytest.raises(RuntimeError, match="URL"):
        escenas.abrir_studio("cta", {}, 4.0)
    monkeypatch.setattr(escenas, "_ejecutar", lambda cmd, cwd, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, timeout)))
    with pytest.raises(RuntimeError, match="60 s"):
        escenas.abrir_studio("cta", {}, 4.0)
