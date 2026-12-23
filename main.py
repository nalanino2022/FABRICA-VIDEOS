import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
import edge_tts
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
import requests

FORMATO = os.environ.get("INPUT_FORMATO", "9:16")
DURACION = os.environ.get("INPUT_DURACION", "2_MIN")
TEMA_CUSTOM = os.environ.get("INPUT_TEMA", "").strip()
VOZ = "es-ES-AlvaroNeural"
H = "https://"


def calcular_hora_publicacion():
  ahora_utc = datetime.now(timezone.utc)
  hora_utc = ahora_utc.hour
  mejores_horas_utc = {
      2: (12, 0),
      3: (14, 0),
      4: (16, 0),
      5: (18, 0),
      6: (19, 30),
      7: (21, 0),
      8: (20, 30),
  }
  if hora_utc in mejores_horas_utc:
    h_pub, m_pub = mejores_horas_utc[hora_utc]
    fecha_pub = ahora_utc.replace(
        hour=h_pub, minute=m_pub, second=0, microsecond=0
    )
    if fecha_pub <= ahora_utc:
      fecha_pub += timedelta(days=1)
  else:
    fecha_pub = ahora_utc + timedelta(hours=2)
  return fecha_pub.strftime("%Y-%m-%dT%H:%M:%SZ")


def obtener_tendencia():
  if TEMA_CUSTOM:
    return TEMA_CUSTOM
  url = H + "trends.google" + ".es/trending/rss?geo=ES"
  try:
    resp = requests.get(url, timeout=15)
    root = ET.fromstring(resp.content)
    temas = [item.find("title").text for item in root.findall(".//item")[:8]]
    return ", ".join(temas)
  except Exception:
    return (
        "psicología oscura, secretos históricos, datos del universo que asustan"
    )


def generar_guion(tendencias):
  print("1. Generando guion con IA...", flush=True)
  if DURACION == "2_MIN":
    longitud = (
        "un guion ultra-viral de unas 240 palabras (unos 90 segundos) dividido"
        " en 12 escenas cortas"
    )
  elif DURACION == "3_MIN":
    longitud = (
        "un guion viral completo de unas 400 palabras (casi 3 minutos) dividido"
        " en 16 escenas dinámicas"
    )
  else:
    longitud = (
        "un documental magnético de unas 1500 palabras (más de 10 minutos)"
        " dividido en 25 escenas"
    )

  instruccion_tema = (
      f"Escribe sobre este tema exacto: {tendencias}."
      if TEMA_CUSTOM
      else (
          f"Tendencias hoy en España: {tendencias}. Elige un tema distinto y"
          " con altísimo potencial viral."
      )
  )

  prompt = f"""
    Eres un guionista experto en vídeos virales de millones de visitas en YouTube y TikTok en español.
    {instruccion_tema}
    REGLAS DE RETENCIÓN:
    - Escena 1: Gancho brutal en 3 segundos (prohibido saludar).
    - Frases cortas, directas y con ritmo rápido.
    - Última escena: Giro final o pregunta para provocar comentarios.
    Escribe {longitud}.
    Devuelve SOLO un JSON válido con esta estructura exacta, sin texto extra:
    {{
      "titulo": "Título irresistible con curiosidad",
      "descripcion": "Descripción corta con hashtags #shorts #curiosidades #viral",
      "escenas": [
        {{"texto": "Frase corta narrada de la escena 1", "busqueda_ingles": "dark mystery galaxy"}}
      ]
    }}
    """
  headers = {
      "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
      "Content-Type": "application/json",
  }
  modelos_gratis = [
      "openrouter/free",
      "deepseek/deepseek-chat-v3-0324:free",
      "google/gemini-2.0-flash-exp:free",
  ]
  api_url = H + "openrouter" + ".ai/api/v1/chat/completions"

  for modelo in modelos_gratis:
    try:
      data = {
          "model": modelo,
          "messages": [{"role": "user", "content": prompt}],
      }
      r = requests.post(api_url, headers=headers, json=data, timeout=90)
      resp_json = r.json()
      if "choices" in resp_json and resp_json["choices"]:
        msg = resp_json["choices"][0].get("message", {})
        contenido = msg.get("content") or ""
        inicio = contenido.find("{")
        fin = contenido.rfind("}") + 1
        if inicio != -1 and fin > inicio:
          print(f"Guion listo usando {modelo}", flush=True)
          return json.loads(contenido[inicio:fin])
    except Exception as e:
      print(f"Reintentando tras fallo en {modelo}: {e}", flush=True)

  raise RuntimeError("Ningún modelo gratuito respondió a tiempo.")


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


async def crear_audio_y_subtitulos(texto, audio_f, srt_f):
  communicate = edge_tts.Communicate(texto, VOZ)
  await asyncio.wait_for(communicate.save(audio_f), timeout=30)

  if not os.path.exists(audio_f) or os.path.getsize(audio_f) < 1000:
    raise RuntimeError(f"Error: el audio {audio_f} se genero vacio.")

  duracion = obtener_duracion(audio_f)
  if duracion <= 0.5 or duracion > 60:
    duracion = 5.0

  # Subtitulos ultracortos de 2 en 2 palabras sincronizados por vocales y pausas
  palabras = texto.split()
  bloques = [
      " ".join(palabras[i : i + 2]) for i in range(0, len(palabras), 2)
  ] or [texto]
  vocales = set("aeiouáéíóúAEIOUÁÉÍÓÚ")

  pesos = []
  for b in bloques:
    num_vocales = sum(1 for c in b if c in vocales) or 1
    pausa = (
        3.5
        if b.endswith((".", "!", "?"))
        else (1.8 if b.endswith((",", ";", ":")) else 0)
    )
    pesos.append(num_vocales + pausa)
  total_peso = sum(pesos) or 1

  def fmt_tiempo(seg):
    h, m, s = int(seg // 3600), int((seg % 3600) // 60), int(seg % 60)
    ms = int((seg - int(seg)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

  t_actual = 0.0
  with open(srt_f, "w", encoding="utf-8") as f:
    for idx, (bloque, peso) in enumerate(zip(bloques, pesos), 1):
      dur_bloque = (peso / total_peso) * duracion
      f.write(
          f"{idx}\n{fmt_tiempo(t_actual)} -->"
          f" {fmt_tiempo(min(t_actual + dur_bloque, duracion))}\n{bloque.upper()}\n\n"
      )
      t_actual += dur_bloque
  return duracion


def descargar_clip_pixabay(query, archivo, ancho, alto):
  key = os.environ["PIXABAY_API_KEY"]
  for q_try in [query, "abstract", "nature"]:
    q = urllib.parse.quote(q_try)
    url = f"{H}pixabay" + f".com/api/videos/?key={key}&q={q}&per_page=3"
    try:
      r = requests.get(url, timeout=15).json()
      if r.get("hits"):
        videos = r["hits"][0]["videos"]
        link = videos.get("medium", {}).get("url") or videos.get(
            "small", {}
        ).get("url")
        if link:
          with open(archivo, "wb") as f:
            f.write(requests.get(link, timeout=30).content)
          if os.path.exists(archivo) and obtener_duracion(archivo) > 1.0:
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
  print("3. Inspector de Calidad revisando el video final...", flush=True)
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


def subir_youtube(archivo, titulo, descripcion):
  fecha_programada = calcular_hora_publicacion()
  print(
      f"4. Subiendo y programando video para {fecha_programada}...", flush=True
  )
  token_url = H + "oauth2.googleapis" + ".com/token"
  creds = Credentials(
      None,
      refresh_token=os.environ["YT_REFRESH_TOKEN"],
      token_uri=token_url,
      client_id=os.environ["YT_CLIENT_ID"],
      client_secret=os.environ["YT_CLIENT_SECRET"],
  )
  youtube = build("youtube", "v3", credentials=creds)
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
  print("5. ¡Video subido y programado con exito!", flush=True)


async def main():
  tendencias = obtener_tendencia()
  guion = generar_guion(tendencias)
  segmentos = []
  ancho, alto = ("1080", "1920") if FORMATO == "9:16" else ("1920", "1080")
  estilo_sub = (
      "FontName=DejaVu Sans,FontSize=13,Bold=1,PrimaryColour=&H0000FFFF,"
      "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Alignment=2,MarginV=55"
  )

  total = len(guion["escenas"])
  for i, escena in enumerate(guion["escenas"]):
    print(f"2. Procesando escena {i+1}/{total}...", flush=True)
    audio_f, srt_f, clip_f, seg_f = (
        f"a_{i}.mp3",
        f"sub_{i}.srt",
        f"v_{i}.mp4",
        f"s_{i}.mov",
    )
    dur = await crear_audio_y_subtitulos(escena["texto"], audio_f, srt_f)
    descargar_clip_pixabay(escena["busqueda_ingles"], clip_f, ancho, alto)
    filtro = (
        f"scale={ancho}:{alto}:force_original_aspect_ratio=increase,"
        f"crop={ancho}:{alto},fps=30,subtitles={srt_f}:force_style='{estilo_sub}'"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-stream_loop",
        "-1",
        "-i",
        clip_f,
        "-i",
        audio_f,
        "-t",
        f"{dur:.2f}",
        "-vf",
        filtro,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "44100",
        "-ac",
        "2",
        seg_f,
    ]
    subprocess.run(cmd, check=True, timeout=60)
    segmentos.append(f"file '{seg_f}'")

  with open("lista.txt", "w") as f:
    f.write("\n".join(segmentos))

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
          "-c:v",
          "copy",
          "-c:a",
          "aac",
          "-b:a",
          "192k",
          "final.mp4",
      ],
      check=True,
      timeout=90,
  )
  revisar_video("final.mp4")
  subir_youtube("final.mp4", guion["titulo"], guion["descripcion"])


if __name__ == "__main__":
  asyncio.run(main())
