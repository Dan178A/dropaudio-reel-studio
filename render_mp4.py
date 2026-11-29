"""Exportador MP4: de la línea de tiempo neutra (``reel_studio.linea_tiempo``) al reel terminado, sin CapCut.

``exportar(plan, destino, cfg, log)`` hace tres cosas:
  1. cuerpo  : cada clip a 1080x1920 / 30 fps (recorte para llenar, fondo desenfocado si es horizontal, zoom lento
               en las fotos) y todos pegados en un solo video con el sonido real de los clips;
  2. audio   : sonido real + voz en off + cama musical -> ``entrega_audio.mezclar`` (duck y master a -14 LUFS);
  3. final   : textos de marca, subtítulos y frases de la voz encima, y codificación para Instagram.
El cuerpo y el audio se guardan en la carpeta del reel: un gancho de prueba (``reusar=True``) solo repite el paso 3.

ffmpeg y ffprobe en el PATH. Numpy y Pillow (los PNG de texto los hace ``reel_studio.png_texto``).
"""
import os
import subprocess

import entrega_audio

W, H, FPS = 1080, 1920, 30
CREAR = 0x08000000 if os.name == "nt" else 0  # sin ventanas de consola en Windows
LLENAR = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
DESENFOQUE = (f"split[a][b];[a]{LLENAR},boxblur=24:4[bg];"
              f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
# Instagram vuelve a comprimir lo que se sube: se le entrega un archivo con margen (antes salían a ~2 Mbps).
# Todos los clips salen con el MISMO color (bt709, rango de TV): una foto JPG o un video de otro teléfono traen
# otro, y un cambio a mitad del cuerpo reinicia los filtros de ffmpeg y se pierden los textos de ahí en adelante.
COLOR = ("scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
         "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709")
CALIDAD = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-maxrate", "12M", "-bufsize", "24M",
           "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(FPS),
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart"]
CALIDAD_PREVIA = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p", "-r", str(FPS),
                  "-c:a", "aac", "-b:a", "96k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart"]


def _ff(args, cwd=None):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-y", *args], cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=CREAR)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg falló: " + r.stderr.strip()[-1500:])


def _tiene_audio(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", path], capture_output=True, text=True, creationflags=CREAR)
    return bool(r.stdout.strip())


def _cuadros(plan):
    """Cuadros de cada clip, del redondeo de sus bordes en la línea de tiempo: así el video no se corre respecto
    de los textos y la voz por la suma de redondeos clip a clip."""
    return [max(1, round((c["inicio"] + c["segundos"]) * FPS) - round(c["inicio"] * FPS)) for c in plan["clips"]]


def _segmento(c, n, destino):
    seg = n / FPS
    vf = DESENFOQUE if c["escala"] is None else LLENAR
    z = c.get("zoom") or 1.0
    if z > 1.001 and c["tipo"] == "video":  # zoom del jump cut: recorte un poco arriba del centro (la cara queda)
        vf += f",crop=iw/{z:.3f}:ih/{z:.3f}:(iw-ow)/2:(ih-oh)*0.35,scale={W}:{H}"
    if c["tipo"] == "foto":  # zoom lento de 1 a 1,15 (se amplía antes para que no tiemble)
        entrada = ["-loop", "1", "-framerate", str(FPS), "-t", f"{seg:.3f}", "-i", c["path"]]
        vf += (f",scale={W * 2}:{H * 2},zoompan=z='1+0.15*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
               f":d=1:s={W}x{H}:fps={FPS}")
    else:
        entrada = ["-ss", f"{c['desde']:.3f}", "-t", f"{seg + 0.5:.3f}", "-i", c["path"]]
    suena = c["tipo"] == "video" and c["vol"] > 0 and _tiene_audio(c["path"])
    if suena:
        audio = f"[0:a]volume={c['vol']:.3f},aresample={entrega_audio.SR},aformat=channel_layouts=mono,apad[a]"
    else:
        entrada += ["-f", "lavfi", "-i", f"anullsrc=r={entrega_audio.SR}:cl=mono"]
        audio = "[1:a]anull[a]"
    _ff([*entrada, "-filter_complex", f"[0:v]{vf}[c];[c]fps={FPS},setsar=1,{COLOR}[v];{audio}",
         "-map", "[v]", "-map", "[a]", "-frames:v", str(n), "-t", f"{seg:.4f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-c:a", "pcm_s16le", destino])


def _cuerpo(plan, trabajo, log):
    cuadros, lista = _cuadros(plan), []
    for i, (c, n) in enumerate(zip(plan["clips"], cuadros)):
        log("estado", f"«{plan['nombre']}»: preparando clip {i + 1}/{len(plan['clips'])}…")
        _segmento(c, n, os.path.join(trabajo, f"seg{i:03d}.mkv"))
        lista.append(f"file 'seg{i:03d}.mkv'")
    with open(os.path.join(trabajo, "lista.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lista))
    _ff(["-f", "concat", "-safe", "0", "-i", "lista.txt", "-c", "copy", "cuerpo.mkv"], cwd=trabajo)
    return sum(cuadros) / FPS


def _audio(plan, trabajo, total, cfg, log):
    log("estado", f"«{plan['nombre']}»: mezclando voz y música…")
    # el sonido real, parejo entre tomas (la cámara de casco y el teléfono no graban al mismo nivel)
    _ff(["-i", "cuerpo.mkv", "-vn", "-af", "dynaudnorm=f=250:g=15:p=0.7:m=8", "-ac", "1",
         "-ar", str(entrega_audio.SR), "-c:a", "pcm_s16le", "real.wav"], cwd=trabajo)
    tomas = [(n["inicio"], n["wav"]) for n in plan["narracion"] if n.get("wav")]
    voz = entrega_audio.pista_voz(total, os.path.join(trabajo, "real.wav"), tomas)
    if cfg.get("musica", True):
        cama = entrega_audio.cama(total, cues=plan["cues"], drop=plan["drop"], cta=plan["cta_ini"])
    else:
        cama = voz * 0.0
    entrega_audio.mezclar(voz, cama, total, salida=os.path.join(trabajo, "master.wav"))


def _capas(plan, trabajo, total, guia):
    """[(archivo relativo a la carpeta del reel, inicio, duración, fundido)] de todo lo que va encima del video."""
    import reel_studio as rs
    capas = [(os.path.basename(o["png"]), o["inicio"], o["dur"], min(0.3, o["dur"] / 4)) for o in plan["overlays"]]
    txt = os.path.join(plan["out"], "txt")
    os.makedirs(txt, exist_ok=True)
    for k, s in enumerate(plan["subtitulos"]):
        rs.png_texto(s["texto"], os.path.join(txt, f"s{k:03d}.png"), rs.y_px(s["y"]), 64)
        capas.append((f"txt/s{k:03d}.png", s["inicio"], s["dur"], 0.0))
    for k, n in enumerate(plan["narracion"]):
        if n["sobre_escena"] and n.get("wav"):
            continue  # la escena ya trae su texto y la voz se oye: otro rótulo iría fuera del área segura
        y = min(rs.y_px(n["y"]), rs.SEGURA["y1"] - 90)
        rs.png_texto(n["texto"], os.path.join(txt, f"n{k:03d}.png"), y, 46, "PJ.ttf")
        capas.append((f"txt/n{k:03d}.png", n["inicio"], n["dur"], 0.0))
    if guia:
        capas.append((os.path.basename(guia), 0.0, total, 0.0))
    return [(f, max(0.0, a), min(d, total - a), fu) for f, a, d, fu in capas if d > 0.05 and a < total]


def _recortar(png, destino):
    """Deja el PNG en su caja (lo transparente fuera): se superpone un rectángulo chico y no el cuadro entero.
    Devuelve (archivo, x, y)."""
    from PIL import Image
    with Image.open(png) as im:
        im = im.convert("RGBA")
        caja = im.getchannel("A").getbbox() or (0, 0, 2, 2)
        im.crop(caja).save(destino)
    return destino, caja[0], caja[1]


def _final(plan, trabajo, destino, total, previa, guia, log):
    """Textos encima del cuerpo y codificación. Cada capa es UNA imagen fija que ffmpeg repite sola y se muestra
    con enable=between(...): nada de entradas en bucle desfasadas con -itsoffset (ffmpeg 8 se quedaba parado al
    empezar la segunda). Las que llevan fundido se repiten dentro del filtro para poder animar su transparencia."""
    log("estado", f"«{plan['nombre']}»: codificando el video final…")
    capas = _capas(plan, trabajo, total, guia)
    entradas = ["-reinit_filter", "0", "-i", "mp4/cuerpo.mkv", "-i", "mp4/master.wav"]
    filtros, anterior = [], "0:v"
    for k, (archivo, ini, dur, fundido) in enumerate(capas):
        _, x, y = _recortar(os.path.join(plan["out"], archivo), os.path.join(trabajo, f"capa{k:03d}.png"))
        entradas += ["-i", f"mp4/capa{k:03d}.png"]
        capa = f"[{k + 2}:v]format=rgba"
        if fundido > 0:
            capa += f",loop=loop=-1:size=1,setpts=N/{FPS}/TB"
            if ini > 0.01:  # lo que abre el reel entra ya visible: el primer cuadro es la portada en Instagram
                capa += f",fade=t=in:st={ini:.3f}:d={fundido:.3f}:alpha=1"
            capa += (f",fade=t=out:st={ini + dur - fundido:.3f}:d={fundido:.3f}:alpha=1")
        filtros.append(f"{capa}[o{k}];[{anterior}][o{k}]overlay=x={x}:y={y}"
                       f":enable='between(t,{ini:.3f},{ini + dur:.3f})'[v{k}]")
        anterior = f"v{k}"
    filtros.append(f"[{anterior}]" + ("scale=540:960" if previa else "null") + "[vf]")
    # el AAC sube un poco los picos del master (-1.2 dBTP): un limitador a -1.7 deja margen sin mover el volumen
    filtros.append("[1:a]alimiter=limit=0.82:level=0:attack=3:release=60[af]")
    _ff([*entradas, "-filter_complex", ";".join(filtros), "-map", "[vf]", "-map", "[af]", "-t", f"{total:.3f}",
         *(CALIDAD_PREVIA if previa else CALIDAD), os.path.abspath(destino)], cwd=plan["out"])


def exportar(plan, destino, cfg, log, previa=False, guia=None, reusar=False):
    """Escribe el reel en `destino`. Devuelve {"archivo", "segundos", "medidas", "avisos"}; los avisos dicen si
    el master quedó fuera de norma (el archivo se entrega igual, pero queda dicho)."""
    trabajo = os.path.join(plan["out"], "mp4")
    os.makedirs(trabajo, exist_ok=True)
    marca = os.path.join(trabajo, "total.txt")
    if reusar and os.path.exists(marca) and os.path.exists(os.path.join(trabajo, "master.wav")):
        total = float(open(marca, encoding="utf-8").read())
    else:
        total = _cuerpo(plan, trabajo, log)
        _audio(plan, trabajo, total, cfg, log)
        with open(marca, "w", encoding="utf-8") as f:
            f.write(str(total))
    _final(plan, trabajo, destino, total, previa, guia, log)
    medidas, avisos = None, []
    if not previa:
        try:
            medidas = entrega_audio.verificar(destino)
        except AssertionError as e:
            avisos.append(str(e))
            log("error", f"«{plan['nombre']}»: {e}")
        except RuntimeError as e:
            avisos.append(f"No pude medir el audio: {e}")
    return {"archivo": destino, "segundos": round(total, 2), "medidas": medidas, "avisos": avisos}
