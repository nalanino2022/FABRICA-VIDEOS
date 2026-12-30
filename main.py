"""Fábrica de vídeos: guion (OpenRouter) + voz (edge-tts) + clips (Pixabay) + YouTube."""
import asyncio
import json
import os
import random
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import edge_tts
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

FORMATO = os.environ.get("INPUT_FORMATO", "9:16").strip() or "9:16"
DURACION = os.environ.get("INPUT_DURACION", "2_MIN").strip() or "2_MIN"
TEMA = os.environ.get("INPUT_TEMA", "").strip()
REVISAR = os.environ.get("INPUT_REVISAR", "").strip().lower() in ("1", "true", "si", "sí")
MUSICA = os.environ.get("MUSICA", "musica.mp3")
HORA = os.environ.get("INPUT_HORA", "").strip()
MADRID = ZoneInfo("Europe/Madrid")

VERTICAL = FORMATO == "9:16"
ANCHO, ALTO = (1080, 1920) if VERTICAL else (1920, 1080)
FPS = 30
VOZ = "es-ES-XimenaNeural"

PERFILES = {
    "2_MIN": (135, 10, 8, 95) if VERTICAL else (220, 12, 9, 160),
    "3_MIN": (400, 24, 18, 300),
    "5_MIN": (800, 42, 30, 600),
}

SIGLAS = {
    "IA": "i a", "EEUU": "Estados Unidos", "UE": "Unión Europea", "ADN": "a de ene",
    "FBI": "efe be i", "CIA": "cia", "AP": "a pe", "DGT": "de ge te", "IVA": "iva",
}

sesion = requests.Session()

def log(mensaje):
    print(mensaje, flush=True)

def ejecutar(cmd, timeout=600):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"Falló {cmd[0]}:\n{r.stderr[-2000:]}")
    return r.stdout

def ffmpeg(*args, timeout=600):
    ejecutar(["ffmpeg", "-y", "-v", "error", *args], timeout)

def duracion(archivo, flujo=None):
    cmd = ["ffprobe", "-v", "error"]
    if flujo:
        cmd += ["-select_streams", flujo, "-show_entries", "stream=duration"]
    else:
        cmd += ["-show_entries", "format=duration"]
    cmd += ["-of", "default=noprint_wrappers=1:nokey=1", archivo]
    try:
        return float(ejecutar(cmd, 30).strip())
    except (ValueError, RuntimeError):
        return 0.0

def cliente_youtube():
    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2." + "googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)

def analizar_canal(youtube):
    log("0. Analizando el canal...")
    try:
        canal = youtube.channels().list(part="contentDetails", mine=True).execute()
        lista = canal["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        items = youtube.playlistItems().list(
            part="contentDetails", playlistId=lista, maxResults=50
        ).execute().get("items", [])
        ids = [i["contentDetails"]["videoId"] for i in items]
        if not ids:
            return ""
        videos = youtube.videos().list(
            part="snippet,statistics,status", id=",".join(ids)
        ).execute().get("items", [])
    except (HttpError, KeyError, IndexError, OSError) as e:
        log(f"   Aviso: no se pudo leer el canal: {e}")
        return ""

    ahora = datetime.now(timezone.utc)
    historial = []
    for v in videos:
        if v.get("status", {}).get("privacyStatus") != "public":
            continue
        s = v.get("statistics", {})
        fecha = datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))
        dias = max((ahora - fecha).total_seconds() / 86400, 1)
        vistas, likes = int(s.get("viewCount", 0)), int(s.get("likeCount", 0))
        puntos = (vistas + 15 * likes + 30 * int(s.get("commentCount", 0))) / dias ** 0.5
        historial.append((puntos, v["snippet"]["title"], vistas, likes, dias))

    texto = ""
    maduros = sorted((h for h in historial if h[4] >= 2), reverse=True)
    if maduros:
        texto += "\nVÍDEOS QUE MEJOR FUNCIONAN (imita temática y tono):\n"
        texto += "".join(f"- {t} ({v} vistas, {l} likes)\n" for _, t, v, l, _ in maduros[:3])
    if len(maduros) >= 6:
        texto += "VÍDEOS QUE PEOR FUNCIONAN (evita ese enfoque):\n"
        texto += "".join(f"- {t} ({v} vistas)\n" for _, t, v, _, _ in maduros[-3:])
    titulos = [v["snippet"]["title"] for v in videos]
    texto += "TEMAS YA USADOS (no los repitas):\n- " + "\n- ".join(titulos) + "\n"
    return texto

def hora_publicacion(ahora=None, hora=HORA):
    local = (ahora or datetime.now(timezone.utc)).astimezone(MADRID)
    candidatas = []
    for texto in ([hora] if hora else ["09:00", "16:00", "23:00"]):
        h, m = map(int, texto.split(":"))
        for d in range(3):
            c = (local + timedelta(days=d)).replace(hour=h, minute=m, second=0, microsecond=0)
            if c > local + timedelta(minutes=30):
                candidatas.append(c)
    return min(candidatas).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def subir_youtube(youtube, archivo, guion):
    estado = {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
    if not REVISAR:
        estado["publishAt"] = hora_publicacion()
    body = {
        "snippet": {
            "title": re.sub(r"[<>]", "", guion["titulo"])[:100],
            "description": re.sub(r"[<>]", "", guion["descripcion"])[:4900],
            "categoryId": "22",
            "defaultLanguage": "es",
            "defaultAudioLanguage": "es-ES",
        },
        "status": estado,
    }
    log(f"5. Subiendo ({estado.get('publishAt', 'privado, para revisar')})...")
    media = MediaFileUpload(str(archivo), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    peticion = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    respuesta, fallos = None, 0
    while respuesta is None:
        try:
            _, respuesta = peticion.next_chunk()
            fallos = 0
        except (HttpError, OSError) as e:
            codigo = getattr(getattr(e, "resp", None), "status", None)
            if codigo and codigo < 500:
                raise
            fallos += 1
            if fallos > 5:
                raise
            time.sleep(2 ** fallos)
    log(f"6. Subido: https://youtu.be{respuesta['id']}")
    return respuesta["id"]


def tendencias():
    if TEMA:
        return TEMA
    try:
        r = sesion.get(
            "https://trends.google." + "es/trending/rss?geo=ES",
            headers={"User-Agent": "Mozilla/5.0"}, timeout=15,
        )
        r.raise_for_status()
        temas = [t.text for t in ET.fromstring(r.content).findall(".//item/title") if t.text][:10]
        if temas:
            random.shuffle(temas)
            return ", ".join(temas)
    except (requests.RequestException, ET.ParseError) as e:
        log(f"   Aviso: sin tendencias ({e})")
    return random.choice([
        "psicología y manipulación cotidiana", "misterios históricos sin resolver",
        "datos del universo que desafían la lógica", "curiosidades del cerebro humano",
        "lugares prohibidos del planeta", "inventos surgidos por accidente",
    ])

def crear_prompt(tema, contexto):
    palabras, escenas, _, _ = PERFILES[DURACION]
    etiquetas = "#shorts #curiosidades #sabiasque" if VERTICAL else "#documental #curiosidades #historia"
    encargo = (
        f"Escribe sobre este tema exacto: {tema}." if TEMA else
        f"Inspiración de actualidad: {tema}.\nElige UN tema nuevo que encaje con los vídeos que mejor funcionan."
    )
    return f"""Eres un creador de contenido español contando una historia fascinante a un amigo en YouTube.
{encargo}
{contexto}
Escribe unas {palabras} palabras repartidas en unas {escenas} escenas.

REGLAS DE ESTILO HUMANO:
- Prohibido usar clichés de IA: nada de "¿Sabías que...?", "En conclusión", "Adentrémonos", "Un dato fascinante" ni listas frías tipo enciclopedia.
- Hila cada escena con la anterior usando conectores naturales ("Y aquí es donde la cosa se tuerce...", "Lo curioso es que...", "Pero nadie esperaba que...").
- Aporta contexto, ironía suave o reflexión personal sobre por qué importa lo que cuentas.
- Solo datos reales y comprobables. Si una tendencia trata de una persona concreta, tragedia o política, elige otro tema.
- La primera escena es un gancho directo de menos de 10 palabras que genere intriga inmediata, sin saludos.
- La última escena cierra con una reflexión o dilema abierto que invite a debatir en comentarios.
- "texto_pantalla": la frase normal, con cifras y siglas.
- "texto_voz": la misma frase con cifras y siglas escritas como se pronuncian.
- "busqueda_ingles": 1 o 2 palabras en inglés de algo físico y visible de esa frase.
- "busqueda_backup": 1 palabra en inglés más general.

Devuelve SOLO JSON válido:
{{"titulo": "máximo 65 caracteres, natural y con gancho", "descripcion": "breve, con {etiquetas}",
"escenas": [{{"texto_pantalla": "", "texto_voz": "", "busqueda_ingles": "", "busqueda_backup": ""}}]}}"""

def validar_guion(texto):
    texto = re.sub(r"<think>.*?</think>", "", texto or "", flags=re.DOTALL)
    ini, fin = texto.find("{"), texto.rfind("}") + 1
    if ini < 0 or fin <= ini:
        raise ValueError("no hay JSON")
    g = json.loads(texto[ini:fin], strict=False)
    titulo = str(g.get("titulo") or "").strip()
    if len(titulo) <= 8 or titulo.lower().startswith("máximo"):
        raise ValueError(f"título no válido: '{titulo}'")
    escenas = []
    for e in g.get("escenas") or []:
        if not isinstance(e, dict):
            continue
        pantalla = str(e.get("texto_pantalla") or e.get("texto") or "").strip()
        if pantalla:
            escenas.append({
                "texto_pantalla": pantalla,
                "texto_voz": str(e.get("texto_voz") or pantalla).strip(),
                "busqueda_ingles": str(e.get("busqueda_ingles") or "nature").strip(),
                "busqueda_backup": str(e.get("busqueda_backup") or "sky").strip(),
            })
    _, _, min_escenas, min_palabras = PERFILES[DURACION]
    total = sum(len(e["texto_voz"].split()) for e in escenas)
    if len(escenas) < min_escenas or total < min_palabras:
        raise ValueError(f"corto: {len(escenas)}/{min_escenas} escenas, {total}/{min_palabras} palabras")
    return {"titulo": titulo, "descripcion": str(g.get("descripcion") or titulo), "escenas": escenas}

def modelos_gratis():
    modelos = ["openrouter/free"]
    try:
        datos = sesion.get("https://openrouter." + "ai/api/v1/models", timeout=20).json()["data"]
        libres = [
            m for m in datos
            if m["id"].endswith(":free")
            and m.get("context_length", 0) >= 32000
            and not re.search(r"-(1\.7b|3b|4b)\b", m["id"].lower())
            and "text" in m.get("architecture", {}).get("output_modalities", ["text"])
        ]
        libres.sort(
            key=lambda m: (
                m.get("top_provider", {}).get("max_completion_tokens") or 0,
                m.get("context_length", 0),
            ),
            reverse=True,
        )
        modelos += [m["id"] for m in libres[:8]]
    except (requests.RequestException, KeyError, ValueError) as e:
        log(f"   Aviso: no se pudo listar modelos ({e})")
    return modelos

def generar_guion(tema, contexto):
    log(f"1. Guion ({FORMATO} | {DURACION}) sobre: {tema}")
    clave = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not clave:
        raise RuntimeError("Falta el secreto OPENROUTER_API_KEY.")
    cabeceras = {"Authorization": f"Bearer {clave}", "X-Title": "Fabrica de Videos"}
    prompt = crear_prompt(tema, contexto)
    for modelo in modelos_gratis():
        for intento in range(2):
            try:
                r = sesion.post(
                "https://openrouter." + "ai/api/v1/chat/completions",
                    headers=cabeceras, timeout=150 if DURACION == "5_MIN" else 90,
                    json={"model": modelo, "temperature": 0.8,
                          "messages": [{"role": "user", "content": prompt}]},
                )
                if r.status_code == 401:
                    raise RuntimeError("OPENROUTER_API_KEY no es válida.")
                if r.status_code in (400, 402, 403, 404):
                    log(f"   {modelo}: error {r.status_code}")
                    break
                if r.status_code == 429:
                    log(f"   {modelo}: límite de peticiones")
                    time.sleep(10 * (intento + 1))
                    continue
                r.raise_for_status()
                guion = validar_guion(r.json()["choices"][0]["message"].get("content"))
                log(f"   {modelo}: '{guion['titulo']}' ({len(guion['escenas'])} escenas)")
                return guion
            except (requests.RequestException, KeyError, IndexError, ValueError) as e:
                log(f"   {modelo} (intento {intento + 1}): {e}")
                time.sleep(2)
    raise RuntimeError("Ningún modelo gratuito devolvió un guion válido.")


def limpiar_para_voz(texto):
    texto = re.sub(r"\b([A-Z]{1,4})-?(\d+)\b", r"\1 \2", texto)
    texto = re.sub(r"\b[A-Z]{2,5}\b", lambda m: SIGLAS.get(m[0], m[0]), texto)
    texto = texto.replace(":", ",").replace(";", ",").replace('"', "").replace("«", "").replace("»", "")
    return re.sub(r"\s+", " ", texto).strip()

async def sintetizar(texto, destino):
    vel = f"+{random.randint(2, 6)}%"
    tono = "-2Hz"
    for intento in range(4):
        try:
            opciones = {"rate": vel, "pitch": tono} if intento < 2 else {}
            try:
                com = edge_tts.Communicate(texto, VOZ, boundary="WordBoundary", **opciones)
            except TypeError:
                com = edge_tts.Communicate(texto, VOZ, **opciones)
            marcas = []
            with open(destino, "wb") as f:
                async for trozo in com.stream():
                    if trozo["type"] == "audio":
                        f.write(trozo["data"])
                    elif trozo["type"] == "WordBoundary":
                        ini = trozo["offset"] / 1e7
                        marcas.append((ini, ini + trozo["duration"] / 1e7))
            if Path(destino).stat().st_size > 1000:
                return marcas
        except Exception as e:
            log(f"   Reintento de voz ({intento + 1}): {e}")
        await asyncio.sleep(2 ** intento)
    raise RuntimeError(f"No se pudo grabar: {texto}")

def tiempos_palabras(palabras, marcas, dur):
    if len(palabras) == len(marcas):
        return marcas
    ini = marcas[0][0] if marcas else 0.0
    fin = marcas[-1][1] if marcas else dur
    pesos = [len(p) + 1 for p in palabras]
    t, salida = ini, []
    for peso in pesos:
        paso = (fin - ini) * peso / sum(pesos)
        salida.append((t, t + paso))
        t += paso
    return salida

def bloques_subtitulos(texto, marcas, dur, desplazamiento):
    palabras = texto.split()
    tiempos = [(min(a, dur), min(b, dur)) for a, b in tiempos_palabras(palabras, marcas, dur)]
    bloques, i = [], 0
    while i < len(palabras):
        dos = i + 1 < len(palabras) and len(palabras[i] + palabras[i + 1]) <= 14 \
            and not palabras[i].endswith((".", ",", ":", "?", "!"))
        j = i + (2 if dos else 1)
        bloques.append([desplazamiento + tiempos[i][0], desplazamiento + tiempos[j - 1][1],
                        " ".join(palabras[i:j])])
        i = j
    for a, b in zip(bloques, bloques[1:]):
        a[1] = b[0]
    if bloques:
        bloques[-1][1] = desplazamiento + dur
    return bloques

def formatear_texto_ass(texto):
    limpio = re.sub(r"[{}]", "", texto).upper()
    palabras = limpio.split()
    salida = []
    for p in palabras:
        # Destaca en blanco cifras o palabras clave largas para romper bloques planos
        if any(c.isdigit() for c in p) or (len(p) >= 7 and random.random() < 0.45):
            salida.append(f"{{\\c&H00FFFFFF&}}{p}{{\\c&H0000FFFF&}}")
        else:
            salida.append(p)
    return " ".join(salida)

def escribir_ass(bloques, destino):
    def t(seg):
        cs = int(round(seg * 100))
        return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"

    tam = random.randint(96, 104) if VERTICAL else random.randint(75, 82)
    margen = random.randint(540, 580) if VERTICAL else random.randint(85, 105)
    cabecera = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ANCHO}
PlayResY: {ALTO}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: S,DejaVu Sans,{tam},&H0000FFFF,&H00000000,&H80000000,-1,1,7,2,2,80,80,{margen}

[Events]
Format: Layer, Start, End, Style, Text
"""
    lineas = [
        f"Dialogue: 0,{t(a)},{t(b)},S,{{\\fscx88\\fscy88\\t(0,85,\\fscx100\\fscy100)}}"
        f"{formatear_texto_ass(texto)}"
        for a, b, texto in bloques
    ]
    Path(destino).write_text(cabecera + "\n".join(lineas) + "\n", encoding="utf-8")

async def narrar(escenas, carpeta):
    log("2. Grabando la voz...")
    wavs, duraciones, bloques, cursor = [], [], [], 0.0
    for i, e in enumerate(escenas):
        mp3, wav = carpeta / f"voz_{i}.mp3", carpeta / f"voz_{i}.wav"
        texto_limpio = limpiar_para_voz(e["texto_voz"])
        marcas = await sintetizar(texto_limpio, mp3)
        pausa = random.uniform(0.32, 0.45) if texto_limpio.endswith(("?", "...", "!")) else random.uniform(0.10, 0.22)
        ffmpeg("-i", mp3, "-af", f"apad=pad_dur={pausa:.2f}", "-ar", 48000, "-ac", 2, wav)
        dur = duracion(wav)
        if dur <= 0.2:
            raise RuntimeError(f"Audio vacío en la escena {i + 1}")
        bloques += bloques_subtitulos(e["texto_pantalla"], marcas, dur, cursor)
        cursor += dur
        wavs.append(wav)
        duraciones.append(dur)
    lista = carpeta / "voces.txt"
    lista.write_text("".join(f"file '{w.name}'\n" for w in wavs))
    voz = carpeta / "voz.wav"
    ffmpeg("-f", "concat", "-safe", 0, "-i", lista, "-c", "copy", voz)
    escribir_ass(bloques, carpeta / "subs.ass")
    return voz, duraciones


def descargar_clip(consultas, destino, usados):
    clave = os.environ["PIXABAY_API_KEY"]
    for q in dict.fromkeys(c.strip() for c in consultas if c and c.strip()):
        try:
            r = sesion.get(
                "https://pixabay.com" + "/api/videos/",
                timeout=20,
                params={"key": clave, "q": q[:100], "per_page": 30, "safesearch": "true"},
            )
            r.raise_for_status()
            hits = [h for h in r.json().get("hits", []) if h["id"] not in usados]
            hits.sort(key=lambda h: (h["videos"]["medium"]["height"] > h["videos"]["medium"]["width"]) != VERTICAL)
            for h in random.sample(hits[:6], len(hits[:6])):
                v = h["videos"]
                opciones = [v.get("large"), v.get("medium"), v.get("small")] if VERTICAL else [v.get("medium"), v.get("small")]
                url = next((o["url"] for o in opciones if o and o.get("url") and o.get("size", 0) < 60_000_000), None)
                if not url:
                    continue
                with sesion.get(url, stream=True, timeout=60) as d:
                    d.raise_for_status()
                    with open(destino, "wb") as f:
                        for trozo in d.iter_content(1 << 20):
                            f.write(trozo)
                if duracion(destino) > 1:
                    usados.add(h["id"])
                    log(f"      clip: '{q}'")
                    return True
        except (requests.RequestException, KeyError, ValueError) as e:
            log(f"      Pixabay falló con '{q}': {type(e).__name__}")
    return False

def filtro_camara(cuadros):
    modo = random.choice(["zoom_in", "zoom_out", "pan_der", "pan_izq"])
    if modo == "zoom_in":
        zp = f"z='1+0.08*(on/{cuadros})':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2'"
    elif modo == "zoom_out":
        zp = f"z='1.08-0.08*(on/{cuadros})':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2'"
    elif modo == "pan_der":
        zp = f"z='1.06':x='(iw-iw/zoom)*(on/{cuadros})':y='ih/2-ih/zoom/2'"
    else:
        zp = f"z='1.06':x='(iw-iw/zoom)*(1-on/{cuadros})':y='ih/2-ih/zoom/2'"
    return (
        f"fps={FPS},scale={ANCHO}:{ALTO}:force_original_aspect_ratio=increase,crop={ANCHO}:{ALTO},"
        f"zoompan={zp}:d=1:s={ANCHO}x{ALTO}:fps={FPS},eq=contrast=1.04:saturation=1.08,vignette=PI/6,setsar=1"
    )

def preparar_clips(escenas, duraciones, carpeta):
    segmentos, usados, fallos, t, cuadros_hechos = [], set(), 0, 0.0, 0
    for i, (e, dur) in enumerate(zip(escenas, duraciones)):
        log(f"3. Clip {i + 1}/{len(escenas)} ({dur:.2f}s)")
        t += dur
        cuadros = round(t * FPS) - cuadros_hechos
        cuadros_hechos += cuadros
        clip, seg = carpeta / f"v_{i}.mp4", carpeta / f"s_{i}.mp4"
        ok = descargar_clip(
            [e["busqueda_ingles"], e["busqueda_ingles"].split()[0], e["busqueda_backup"], "nature"],
            clip, usados,
        )
        if ok:
            entrada = ["-stream_loop", -1, "-i", clip]
        else:
            fallos += 1
            entrada = ["-f", "lavfi", "-i", f"color=c=0x101828:s={ANCHO}x{ALTO}:r={FPS}"]
        ffmpeg(*entrada, "-frames:v", cuadros, "-vf", filtro_camara(cuadros), "-an", "-c:v", "libx264",
               "-preset", "veryfast", "-crf", 18, "-pix_fmt", "yuv420p", seg)
        clip.unlink(missing_ok=True)
        segmentos.append(seg)
    if fallos > len(escenas) * 0.2:
        raise RuntimeError(f"Demasiadas escenas sin imagen ({fallos}/{len(escenas)}).")
    lista = carpeta / "clips.txt"
    lista.write_text("".join(f"file '{s.name}'\n" for s in segmentos))
    return lista

def montar(lista, voz, carpeta, final):
    log("4. Montando el vídeo final...")
    ass = str(carpeta / "subs.ass").replace("\\", "/").replace(":", "\\:")
    entradas = ["-f", "concat", "-safe", 0, "-i", lista, "-i", voz]
    normalizar = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"
    if Path(MUSICA).is_file():
        entradas += ["-stream_loop", -1, "-i", MUSICA]
        audio = (
            "[1:a]asplit[v][llave];[2:a]aresample=48000,volume=0.25[m];"
            "[m][llave]sidechaincompress=threshold=0.03:ratio=8:release=400[md];"
            f"[v][md]amix=inputs=2:duration=first:normalize=0,{normalizar}[a]"
        )
    else:
        audio = f"[1:a]{normalizar}[a]"
    ffmpeg(*entradas, "-filter_complex", f"[0:v]subtitles='{ass}'[vid];{audio}",
           "-map", "[vid]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", 21,
           "-pix_fmt", "yuv420p", "-r", FPS, "-c:a", "aac", "-b:a", "192k",
           "-t", f"{duracion(voz):.3f}", "-movflags", "+faststart", final, timeout=3600)

def crear_miniatura(guion, carpeta):
    clave = os.environ["PIXABAY_API_KEY"]
    foto = carpeta / "base_thumb.jpg"
    miniatura = carpeta / "miniatura.jpg"
    consultas = [guion["escenas"][0]["busqueda_ingles"], guion["escenas"][0]["busqueda_backup"], "mystery dark"]
    descargada = False

    for q in dict.fromkeys(c.strip() for c in consultas if c and c.strip()):
        try:
            r = sesion.get(
                "https://pixabay.com" + "/api/",
                timeout=15,
                params={"key": clave, "q": q[:100], "image_type": "photo", "orientation": "horizontal", "per_page": 10},
            )
            r.raise_for_status()
            hits = r.json().get("hits", [])
            if hits:
                url = random.choice(hits[:5]).get("largeImageURL")
                if url:
                    foto.write_bytes(sesion.get(url, timeout=30).content)
                    if foto.stat().st_size > 10_000:
                        descargada = True
                        break
        except (requests.RequestException, KeyError, ValueError):
            continue

    if not descargada:
        ffmpeg("-f", "lavfi", "-i", "color=c=0x1a0b2e:s=1280x720", "-frames:v", 1, foto)

    palabras = [re.sub(r"[^\wáéíóúüñÁÉÍÓÚÜÑ¿?¡!]", "", p) for p in guion["titulo"].upper().split()]
    palabras = [p for p in palabras if p][:4]
    linea1 = " ".join(palabras[:2])
    linea2 = " ".join(palabras[2:4])
    etiqueta = random.choice(["LO QUE OCULTAN", "NADIE LO SABE", "CASO REAL", "INCREIBLE PERO CIERTO"])

    ass_thumb = carpeta / "thumb.ass"
    ass_thumb.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: Tag,DejaVu Sans,34,&H00FFFFFF,&H000000CC,&H000000CC,-1,3,12,0,7,70,70,95
Style: T1,DejaVu Sans,105,&H00FFFFFF,&H00000000,&H90000000,-1,1,9,4,7,65,500,175
Style: T2,DejaVu Sans,112,&H0000FFFF,&H00000000,&H90000000,-1,1,9,4,7,65,500,295

[Events]
Format: Layer, Start, End, Style, Text
Dialogue: 0,0:00:00.00,0:00:05.00,Tag,  {etiqueta}  
Dialogue: 0,0:00:00.00,0:00:05.00,T1,{linea1}
Dialogue: 0,0:00:00.00,0:00:05.00,T2,{linea2}
""", encoding="utf-8")

    ass_ruta = str(ass_thumb).replace("\\", "/").replace(":", "\\:")
    filtro = (
        "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
        "eq=contrast=1.18:saturation=1.28:brightness=-0.04,"
        "drawbox=x=0:y=0:w=760:h=720:color=black@0.68:t=fill,"
        "drawbox=x=760:y=0:w=140:h=720:color=black@0.35:t=fill,"
        "drawbox=x=0:y=0:w=1280:h=720:color=0x00FFFF@0.85:t=10,"
        f"subtitles='{ass_ruta}'"
    )
    ffmpeg("-i", foto, "-vf", filtro, "-frames:v", 1, "-q:v", 2, miniatura)
    return miniatura

def revisar(final):
    v, a = duracion(final, "v:0"), duracion(final, "a:0")
    log(f"   Vídeo {v:.1f}s | audio {a:.1f}s")
    if v < 15 or a < 15 or abs(v - a) > 0.5:
        raise RuntimeError("Calidad rechazada: corte o desfase.")
    if VERTICAL and v > 180:
        raise RuntimeError("Calidad rechazada: un Short no puede pasar de 3 minutos.")

async def main():
    if FORMATO not in ("9:16", "16:9") or DURACION not in PERFILES:
        raise SystemExit(f"Entrada no válida: {FORMATO} / {DURACION}")
    youtube = cliente_youtube()
    guion = generar_guion(tendencias(), analizar_canal(youtube))
    Path("guion.json").write_text(json.dumps(guion, ensure_ascii=False, indent=2), encoding="utf-8")
    final = Path("final.mp4").resolve()
    with tempfile.TemporaryDirectory() as tmp:
        carpeta = Path(tmp)
        voz, duraciones = await narrar(guion["escenas"], carpeta)
        lista = preparar_clips(guion["escenas"], duraciones, carpeta)
        montar(lista, voz, carpeta, final)
        revisar(final)
        video_id = subir_youtube(youtube, final, guion)
        if not VERTICAL:
            log("7. Creando y subiendo portada llamativa...")
            thumb = crear_miniatura(guion, carpeta)
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumb), mimetype="image/jpeg"),
            ).execute()

if __name__ == "__main__":
    asyncio.run(main())
