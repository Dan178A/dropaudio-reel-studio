"""Voz en off GRATIS para los reels: voces neuronales de Microsoft Edge (paquete ``edge-tts``).

API pública: ``sintetizar(texto, carpeta, voz=VOZ)`` -> ruta del WAV (44.1 kHz mono) o ``None``.
Fail-soft: sin el paquete, sin internet o si el servicio falla devuelve ``None`` y el reel sigue (en CapCut
todavía se puede aplicar Texto a voz a mano). Cada frase se guarda en caché por su texto y su voz, así que
volver a exportar no vuelve a pedirla.

Límites reales: es el servicio de lectura en voz alta de Edge usado por un cliente no oficial; no cuesta nada
ni pide clave, pero necesita internet y Microsoft puede cambiarlo sin aviso. Si un día deja de servir, solo
hay que cambiar ``_generar``.
"""
import hashlib
import os
import shutil
import subprocess

VOZ = "es-VE-SebastianNeural"  # venezolana, masculina
VOCES = {"es-VE-SebastianNeural": "Sebastián (Venezuela)", "es-VE-PaolaNeural": "Paola (Venezuela)",
         "es-CO-GonzaloNeural": "Gonzalo (Colombia)", "es-CO-SalomeNeural": "Salomé (Colombia)",
         "es-MX-JorgeNeural": "Jorge (México)", "es-MX-DaliaNeural": "Dalia (México)"}
SR = 44100
ESPERA_S = 30
CREAR = 0x08000000 if os.name == "nt" else 0  # sin ventana de consola para ffmpeg en Windows


def disponible():
    try:
        import edge_tts  # noqa: F401
        return bool(shutil.which("ffmpeg"))
    except ImportError:
        return False


def _generar(texto, voz, mp3):
    """Pide la frase al servicio y la deja en `mp3`. Lanza si algo falla."""
    import asyncio
    import edge_tts
    asyncio.run(asyncio.wait_for(edge_tts.Communicate(texto, voz).save(mp3), ESPERA_S))


def sintetizar(texto, carpeta, voz=VOZ):
    texto = " ".join(str(texto or "").split())
    if not texto:
        return None
    clave = hashlib.sha1(f"{voz}|{texto}".encode("utf-8")).hexdigest()[:16]
    destino = os.path.join(carpeta, clave + ".wav")
    if os.path.exists(destino) and os.path.getsize(destino) > 2000:
        return destino
    mp3, tmp = destino + ".mp3", destino + ".tmp.wav"
    try:
        os.makedirs(carpeta, exist_ok=True)
        _generar(texto, voz, mp3)
        # sin el silencio del principio (la frase entra en su segundo) y a un nivel parejo entre frases
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mp3, "-af",
                            "silenceremove=start_periods=1:start_threshold=-45dB,loudnorm=I=-16:TP=-2:LRA=7",
                            "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", tmp], capture_output=True, creationflags=CREAR)
        if r.returncode != 0 or os.path.getsize(tmp) < 2000:
            return None
        os.replace(tmp, destino)
        return destino
    except Exception:
        return None
    finally:
        for f in (mp3, tmp):
            try:
                os.remove(f)
            except OSError:
                pass
