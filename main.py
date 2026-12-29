import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import random
import re
import subprocess
import time
import urllib.parse
import xml.etree.ElementTree as ET
import edge_tts
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
import requests

FORMATO = os.environ.get("INPUT_FORMATO", "9:16").strip()
DURACION = os.environ.get("INPUT_DURACION", "2_MIN").strip()
TEMA_CUSTOM = os.environ.get("INPUT_TEMA", "").strip()

VOZ = "es-ES-XimenaNeural"
H = "https://"


def obtener_cliente_youtube():
    token_url = H + "oauth2.googleapis" + ".com/token"
    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri=token_url,
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
    )
    return build("youtube", "v3", credentials=creds)


def analizar_rendimiento_canal(youtube):
    print("0. Analizando historial y rendimiento del canal...", flush=True)
    try:
        search_res = (
            youtube.search()
            .list(
                part="id",
                forMine=True,
                type="video",
                order="date",
                maxResults=25,
            )
            .execute()
        )
        video_ids = [
            item["id"]["videoId"] for item in search_res.get("items", [])
        ]
        if not video_ids:
            print("   -> Canal sin vídeos previos registrados.", flush=True)
            return ""

        videos_res = (
            youtube.videos()
            .list(part="snippet,statistics", id=",".join(video_ids))
            .execute()
        )

        historial = []
        titulos_recientes = []
        for v in videos_res.get("items", []):
            titulo = v["snippet"]["title"]
            titulos_recientes.append(titulo)
            stats = v.get("statistics", {})
            views = int(stats.get("viewCount", 0))
            likes = int(stats.get("likeCount", 0))
            comments = int(stats.get("commentCount", 0))
            score = views + (likes * 15) + (comments * 30)
            historial.append({
                "titulo": titulo,
                "vistas": views,
                "likes": likes,
                "score": score,
            })

        historial.sort(key=lambda x: x["score"], reverse=True)
        mejores = historial[:3]
        peores = historial[-3:] if len(historial) >= 6 else []

        texto = "\nDATOS REALES DE RENDIMIENTO DE MI CANAL (ÚSALOS COMO GUÍA):\n"
        texto += "✅ VÍDEOS CON MÁS ÉXITO (replica su temática, tono y tipo de curiosidad):\n"
        for m in mejores:
            texto += f"- \"{m['titulo']}\" ({m['vistas']} vistas, {m['likes']} likes)\n"

        if peores:
            texto += "❌ VÍDEOS CON PEOR RENDIMIENTO (evita estas temáticas o enfoques):\n"
            for p in peores:
                texto += f"- \"{p['titulo']}\" ({p['vistas']} vistas, {p['likes']} likes)\n"

        texto += (
            "🚫 TÍTULOS YA PUBLICADOS (PROHIBIDO REPETIR ESTOS TEMAS):\n- "
            + "\n- ".join(titulos_recientes[:12])
            + "\n"
        )

        print(
            f"   -> Analizados {len(historial)} vídeos. Top actual:"
            f" '{mejores[0]['titulo']}' ({mejores[0]['vistas']} vistas)",
            flush=True,
        )
        return texto

    except Exception as e:
        print(
            f"   -> Aviso: No se pudo leer el canal (revisa scopes OAuth): {e}",
            flush=True,
        )
        return ""


def calcular_hora_publicacion():
    ahora_utc = datetime.now(timezone.utc)
    mapa_nocturno = {
        0: (17, 0),
        1: (8, 0),
        2: (15, 0),
        3: (22, 0),
    }
    if ahora_utc.hour in mapa_nocturno:
        h_pub, m_pub = mapa_nocturno[ahora_utc.hour]
        return ahora_utc.replace(
            hour=h_pub, minute=m_pub, second=0, microsecond=0
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

    mejores_slots_utc = [(8, 0), (15, 0), (22, 0)]
    for h_pub, m_pub in mejores_slots_utc:
        candidata = ahora_utc.replace(
            hour=h_pub, minute=m_pub, second=0, microsecond=0
        )
        if candidata > ahora_utc + timedelta(minutes=30):
            return candidata.strftime("%Y-%m-%dT%H:%M:%SZ")

    manana = (ahora_utc + timedelta(days=1)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    return manana.strftime("%Y-%m-%dT%H:%M:%SZ")


def obtener_tendencia():
    if TEMA_CUSTOM:
        return TEMA_CUSTOM
    url = H + "trends.google" + ".es/trending/rss?geo=ES"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        root = ET.fromstring(resp.content)
        temas = [
            item.find("title").text
            for item in root.findall(".//item")[:10]
            if item.find("title") is not None
        ]
        if temas:
            seleccion = random.sample(temas, min(4, len(temas)))
            return ", ".join(seleccion)
    except Exception:
        pass

    temas_respaldo = [
        "psicología oscura y manipulación cotidiana",
        "misterios históricos sin resolver",
        "datos del universo que desafían la lógica",
        "curiosidades sobre el cerebro humano",
        "lugares prohibidos del planeta",
        "inventos que cambiaron el mundo por accidente",
    ]
    return random.choice(temas_respaldo)


def generar_guion(tendencias, contexto_canal=""):
    print(
        f"1. Generando guion ({FORMATO} | {DURACION}) sobre: {tendencias}...",
        flush=True,
    )
    if DURACION == "2_MIN":
        if FORMATO == "9:16":
            longitud = (
                "un guion de YouTube Short ultra dinámico de unas 150 palabras"
                " (unos 55 segundos) dividido en 10 escenas cortas y de ritmo rápido"
            )
            min_escenas = 7
        else:
            longitud = (
                "un guion viral de unas 220 palabras (unos 85 segundos) dividido en 12"
                " escenas cortas"
            )
            min_escenas = 7
    elif DURACION == "3_MIN":
        longitud = (
            "un guion viral completo de unas 380 palabras (casi 3 minutos) dividido"
            " en 16 escenas dinámicas"
        )
        min_escenas = 10
    else:
        longitud = (
            "un documental profundo y magnético de al menos 1650 palabras (entre"
            " 10 y 12 minutos de narración) dividido en 35 escenas detalladas"
        )
        min_escenas = 18

    tag_formato = (
        "#shorts #curiosidades #sabiasque"
        if FORMATO == "9:16"
        else "#documental #curiosidades #historia"
    )

    if TEMA_CUSTOM:
        instruccion_tema = f"Escribe sobre este tema exacto: {tendencias}."
    else:
        instruccion_tema = (
            f"Inspiración de actualidad: {tendencias}.\n"
            "REGLA DE SELECCIÓN DE TEMA: Si hay datos de rendimiento de mi canal"
            " más abajo, PRIORIZA crear un tema nuevo que encaje con el estilo y"
            " temática de los VÍDEOS CON MÁS ÉXITO (sin repetir ningún título ya"
            " publicado), combinándolo con algo actual o intrigante. Descarta"
            " temáticas parecidas a los vídeos con peor rendimiento."
        )

    prompt = f"""
    Eres un guionista experto en vídeos virales de YouTube en español de España, especializado en maximizar la retención de audiencia y conseguir nuevos suscriptores.
    {instruccion_tema}
    {contexto_canal}

    REGLAS OBLIGATORIAS:
    - Escena 1: Gancho impactante en 2 segundos que frene el scroll al instante (prohibido saludar o hacer introducciones lentas).
    - Ritmo: Cada escena debe aportar un dato nuevo, giro o tensión cada 4-5 segundos para que nadie abandone el vídeo.
    - Cada escena debe ser UNA sola frase natural, directa y cerrada con punto final.
    - Para cada escena dame:
      1) "texto_pantalla": escrita normal (con cifras y siglas reales como "AP-9", "150", "IA").
      2) "texto_voz": exactamente la misma frase con siglas y números escritos con letras tal como se pronuncian (ej. "a pe nueve", "ciento cincuenta", "inteligencia artificial").
      3) "busqueda_ingles": SOLO 1 o 2 palabras en inglés de un objeto, lugar o acción FÍSICA y VISIBLE que represente exactamente lo que dice esa frase (ej. si habla de dinero -> "money cash"; si habla del cerebro -> "brain scan"; si habla de miedo -> "scared person"; prohibido conceptos abstractos).
      4) "busqueda_backup": 1 palabra en inglés aún más general sobre esa misma escena por si falla la primera (ej. "finance", "medical", "night").
    - Última escena: Giro final inesperado o pregunta directa que invite a comentar y suscribirse para ver más vídeos así.
    Escribe {longitud}.
    Devuelve SOLO un objeto JSON válido, sin bloques markdown ni texto extra:
    {{
      "titulo": "Pon aquí un título real, llamativo y corto (máximo 65 caracteres)",
      "descripcion": "Descripción breve del vídeo con hashtags {tag_formato}",
      "escenas": [
        {{"texto_pantalla": "Ejemplo de frase en pantalla.", "texto_voz": "Ejemplo de frase en voz.", "busqueda_ingles": "clock ticking", "busqueda_backup": "time"}}
      ]
    }}
    """
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "Falta el secreto OPENROUTER_API_KEY en GitHub Actions."
        )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com",
        "X-Title": "Fabrica de Videos",
    }
    modelos_gratis = [
        "openrouter/free",
        "meta-llama/llama-3.3-70b-instruct:free",
        "google/gemma-3-27b-it:free",
        "mistralai/mistral-small-3.1-24b-instruct:free",
        "qwen/qwen3-32b:free",
        "deepseek/deepseek-r1-0528:free",
    ]
    api_url = H + "openrouter" + ".ai/api/v1/chat/completions"

    for modelo in modelos_gratis:
        for intento in range(2):
            try:
                data = {
                    "model": modelo,
                    "temperature": 0.8,
                    "messages": [{"role": "user", "content": prompt}],
                }
                r = requests.post(api_url, headers=headers, json=data, timeout=50)
                resp_json = r.json()

                if "error" in resp_json:
                    err_msg = (
                        resp_json["error"].get("message", resp_json["error"])
                        if isinstance(resp_json["error"], dict)
                        else resp_json["error"]
                    )
                    print(f"API error en {modelo}: {err_msg}", flush=True)
                    if r.status_code in (400, 401, 402, 404):
                        break
                    time.sleep(3)
                    continue

                if "choices" in resp_json and resp_json["choices"]:
                    msg = resp_json["choices"][0].get("message", {})
                    contenido = (msg.get("content") or "").strip()
                    contenido = re.sub(
                        r"<think>.*?</think>", "", contenido, flags=re.DOTALL
                    ).strip()
                    contenido = re.sub(r"^```(?:json)?\s*|\s*```$", "", contenido)
                    inicio = contenido.find("{")
                    fin = contenido.rfind("}") + 1
                    if inicio != -1 and fin > inicio:
                        guion = json.loads(contenido[inicio:fin], strict=False)
                        titulo = str(guion.get("titulo", "")).strip()
                        escenas = guion.get("escenas", [])
                        if (
                            len(titulo) > 8
                            and titulo.lower() not in ["titulo", "título", "sin titulo"]
                            and len(escenas) >= min_escenas
                        ):
                            print(
                                f"Guion listo usando {modelo} ({len(escenas)} escenas) |"
                                f" Titulo: {titulo}",
                                flush=True,
                            )
                            return guion
                        else:
                            print(
                                f"Modelo {modelo} devolvio guion insuficiente"
                                f" ({len(escenas)}/{min_escenas} escenas o titulo"
                                f" '{titulo}'), reintentando...",
                                flush=True,
                            )
            except Exception as e:
                print(
                    f"Reintentando tras fallo en {modelo} (intento {intento+1}): {e}",
                    flush=True,
                )
                time.sleep(2)

    raise RuntimeError("Ningún modelo gratuito respondió con un guion válido.")


def limpiar_para_voz(texto):
    texto = re.sub(r"([A-Za-zÁÉÍÓÚÑáéíóúñ])-?(\d+)", r"\1 \2", texto)
    texto = re.sub(
        r"\b([A-ZÁÉÍÓÚÑ]{2,5})\b", lambda m: " ".join(m.group(1)), texto
    )
    return texto.strip()


def obtener_duracion(archivo):
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            archivo,
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return float(res.stdout.strip() or 0.0)


async def generar_narracion_completa(escenas, audio_total, srt_total):
    print("2. Grabando voz natural escena por escena (cero desfase)...", flush=True)

    def fmt_tiempo(seg):
        h, m, s = int(seg // 3600), int((seg % 3600) // 60), int(seg % 60)
        ms = int(round((seg - int(seg)) * 1000))
        if ms == 1000:
            s += 1
            ms = 0
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    archivos_audio = []
    duraciones_escenas = []
    idx_srt = 1
    t_cursor = 0.0

    with open(srt_total, "w", encoding="utf-8") as f_srt:
        for i, escena in enumerate(escenas):
            f_voz = limpiar_para_voz(
                escena.get("texto_voz") or escena.get("texto", "")
            )
            f_pant = (
                escena.get("texto_pantalla") or escena.get("texto", "")
            ).strip()
            mp3_escena = f"voz_esc_{i}.mp3"

            communicate = edge_tts.Communicate(f_voz, VOZ, rate="+4%", pitch="-2Hz")
            await communicate.save(mp3_escena)

            dur_esc = obtener_duracion(mp3_escena)
            if dur_esc <= 0.1:
                raise RuntimeError(f"Fallo al generar audio en escena {i+1}")

            archivos_audio.append(mp3_escena)
            duraciones_escenas.append(dur_esc)

            palabras = f_pant.split()
            bloques = [
                " ".join(palabras[j : j + 2]) for j in range(0, len(palabras), 2)
            ] or [f_pant]
            paso = dur_esc / len(bloques)

            for j, b in enumerate(bloques):
                ini_b = t_cursor + j * paso
                fin_b = t_cursor + (j + 1) * paso
                f_srt.write(
                    f"{idx_srt}\n{fmt_tiempo(ini_b)} -->"
                    f" {fmt_tiempo(fin_b)}\n{b.upper()}\n\n"
                )
                idx_srt += 1

            t_cursor += dur_esc

    with open("lista_audios.txt", "w", encoding="utf-8") as f_list:
        for a in archivos_audio:
            f_list.write(f"file '{a}'\n")

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            "lista_audios.txt",
            "-c",
            "copy",
            audio_total,
        ],
        check=True,
        timeout=60,
    )

    return duraciones_escenas


def descargar_clip_pixabay(query, backup, archivo, ancho, alto, usados):
    key = os.environ["PIXABAY_API_KEY"]
    orientacion = "vertical" if int(alto) > int(ancho) else "horizontal"
    palabra_principal = query.split()[0] if query and query.split() else ""

    intentos = []
    for q_cand in [query, palabra_principal, backup, "abstract dark", "nature cinematic"]:
        q_limpia = (q_cand or "").strip()
        if q_limpia and q_limpia not in intentos:
            intentos.append(q_limpia)

    for q_try in intentos:
        q = urllib.parse.quote(q_try)
        url = (
            f"{H}pixabay" + f".com/api/videos/?key={key}&q={q}"
            f"&orientation={orientacion}&per_page=10"
        )
        try:
            r = requests.get(url, timeout=15).json()
            hits = r.get("hits", [])
            if not hits:
                url_any = f"{H}pixabay" + f".com/api/videos/?key={key}&q={q}&per_page=10"
                hits = requests.get(url_any, timeout=15).json().get("hits", [])

            if hits:
                disponibles = [h for h in hits if h["id"] not in usados] or hits
                elegido = random.choice(disponibles[:4])
                usados.add(elegido["id"])
                videos = elegido["videos"]
                link = videos.get("medium", {}).get("url") or videos.get("small", {}).get("url")
                if link:
                    with open(archivo, "wb") as f:
                        f.write(requests.get(link, timeout=30).content)
                    if os.path.exists(archivo) and obtener_duracion(archivo) > 1.0:
                        print(f"      [Clip encontrado para '{q_try}']", flush=True)
                        return True
        except Exception:
            pass

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s={ancho}x{alto}:d=5",
            archivo,
        ],
        check=True,
        timeout=20,
    )
    return True


def revisar_video(archivo):
    print("4. Inspector de Calidad revisando el video final...", flush=True)
    if not os.path.exists(archivo) or os.path.getsize(archivo) < 200000:
        raise RuntimeError("CALIDAD RECHAZADA: Archivo vacio o muy pequeno.")
    cmd_v = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        archivo,
    ]
    cmd_a = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        archivo,
    ]
    dur_v = float(
        subprocess.run(cmd_v, capture_output=True, text=True).stdout.strip() or 0
    )
    dur_a = float(
        subprocess.run(cmd_a, capture_output=True, text=True).stdout.strip() or 0
    )
    print(f"   -> Video: {dur_v:.1f}s | Audio: {dur_a:.1f}s", flush=True)
    if dur_v < 15 or dur_a < 15 or abs(dur_v - dur_a) > 3.0:
        raise RuntimeError("CALIDAD RECHAZADA: Corte, silencio o desfase detectado.")
    print("   -> ¡APROBADO! Imagen, audio y duracion sincronizados.", flush=True)


def subir_youtube(youtube, archivo, titulo, descripcion):
    fecha_programada = calcular_hora_publicacion()
    print(
        f"5. Subiendo y programando video para {fecha_programada}...", flush=True
    )
    body = {
        "snippet": {
            "title": titulo[:95],
            "description": descripcion,
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": fecha_programada,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(archivo, chunksize=-1, resumable=True)
    youtube.videos().insert(
        part="snippet,status", body=body, media_body=media
    ).execute()
    print("6. ¡Video subido y programado con exito!", flush=True)


async def main():
    youtube = obtener_cliente_youtube()
    contexto_canal = analizar_rendimiento_canal(youtube)
    tendencias = obtener_tendencia()
    guion = generar_guion(tendencias, contexto_canal)
    escenas = guion["escenas"]
    duraciones = await generar_narracion_completa(
        escenas, "voz_total.mp3", "subs_total.srt"
    )

    segmentos = []
    usados = set()
    ancho, alto = ("1080", "1920") if FORMATO == "9:16" else ("1920", "1080")
    total = len(escenas)

    for i, (escena, dur) in enumerate(zip(escenas, duraciones)):
        print(f"3. Preparando clip {i+1}/{total} ({dur:.2f}s)...", flush=True)
        clip_f, seg_f = f"v_{i}.mp4", f"s_{i}.mp4"
        descargar_clip_pixabay(
            escena.get("busqueda_ingles", "abstract"),
            escena.get("busqueda_backup", "dark"),
            clip_f,
            ancho,
            alto,
            usados,
        )
        filtro = (
            f"scale={ancho}:{alto}:force_original_aspect_ratio=increase,"
            f"crop={ancho}:{alto},fps=30"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            clip_f,
            "-t",
            f"{dur:.3f}",
            "-vf",
            filtro,
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            seg_f,
        ]
        subprocess.run(cmd, check=True, timeout=60)
        segmentos.append(f"file '{seg_f}'")

    with open("lista.txt", "w") as f:
        f.write("\n".join(segmentos))

    if FORMATO == "9:16":
        estilo_sub = (
            "FontName=DejaVu Sans,FontSize=13,Bold=1,PrimaryColour=&H0000FFFF,"
            "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Alignment=2,MarginV=55"
        )
    else:
        estilo_sub = (
            "FontName=DejaVu Sans,FontSize=16,Bold=1,PrimaryColour=&H0000FFFF,"
            "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Alignment=2,MarginV=30"
        )

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            "lista.txt",
            "-i",
            "voz_total.mp3",
            "-vf",
            f"fps=30,subtitles=subs_total.srt:force_style='{estilo_sub}'",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-r",
            "30",
            "-g",
            "30",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "final.mp4",
        ],
        check=True,
        timeout=900,
    )

    revisar_video("final.mp4")
    subir_youtube(youtube, "final.mp4", guion["titulo"], guion["descripcion"])


if __name__ == "__main__":
    asyncio.run(main())
