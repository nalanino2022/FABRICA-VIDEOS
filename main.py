import asyncio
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

def obtener_tendencia():
  if TEMA_CUSTOM:
    return TEMA_CUSTOM
  url = H + "trends.google" + ".es/trending/rss?geo=ES"
  try:
    resp = requests.get(url, timeout=15)
    root = ET.fromstring(resp.content)
    temas = [item.find("title").text for item in root.findall(".//item")[:5]]
    return ", ".join(temas)
  except Exception:
    return (
        "psicología oscura, secretos históricos, datos del universo que asustan"
    )

def generar_guion(tendencias):
  print("1. Generando guion con IA...", flush=True)
  if DURACION == "2_MIN":
    longitud = (
        "un guion ultra-viral de unas 260 palabras (unos 90-120 segundos)"
        " dividido en 12 escenas cortas"
    )
  elif DURACION == "3_MIN":
    longitud = (
        "un guion viral completo de unas 420 palabras (casi 3 minutos) dividido"
        " en 16 escenas dinámicas"
    )
  else:
    longitud = (
        "un documental magnético de unas 1600 palabras (más de 10 minutos)"
        " dividido en 25 escenas"
    )

  instruccion_tema = (
      f"Escribe sobre este tema exacto: {tendencias}."
      if TEMA_CUSTOM
      else (
          f"Tendencias hoy en España: {tendencias}. Elige el tema con mayor"
          " potencial viral (o mezcla una tendencia con curiosidad extrema,"
          " misterio o psicología)."
      )
  )

  prompt = f"""
    Eres un guionista experto en vídeos virales de millones de visitas en YouTube y TikTok en español.
    {instruccion_tema}
    REGLAS DE RETENCIÓN OBLIGATORIAS:
    - Escena 1: Gancho brutal en los primeros 3 segundos que genere intriga inmediata (prohibido saludar o decir "en este vídeo").
    - Frases cortas, directas, fáciles de leer en pantalla y con ritmo rápido.
    - Última escena: Giro final sorprendente o pregunta directa para provocar comentarios.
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

async def crear_audio_y_subtitulos(texto, audio_f, srt_f):
  communicate = edge_tts.Communicate(texto, VOZ)
  await asyncio.wait_for(communicate.save(audio_f), timeout=30)

  res = subprocess.run(
      [
          "ffprobe",
          "-v",
          "error",
          "-show_entries",
          "format=duration",
          "-of",
          "default=noprint_wrappers=1:nokey=1",
          audio_f,
      ],
      capture_output=True,
      text=True,
      timeout=15,
  )
  duracion = float(res.stdout.strip() or 5.0)
  if duracion <= 0.5 or duracion > 60:
    duracion = 5.0

  palabras = texto.split()
  bloques = [
      " ".join(palabras[i : i + 4]) for i in range(0, len(palabras), 4)
  ]
  if not bloques:
    bloques = [texto]
  tiempo_bloque = duracion / len(bloques)

  def fmt_tiempo(seg):
    h = int(seg // 3600)
    m = int((seg % 3600) // 60)
    s = int(seg % 60)
    ms = int((seg - int(seg)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

  with open(srt_f, "w", encoding="utf-8") as f:
    for idx, bloque in enumerate(bloques, 1):
      t_ini = fmt_tiempo((idx - 1) * tiempo_bloque)
      t_fin = fmt_tiempo(idx * tiempo_bloque)
      f.write(f"{idx}\n{t_ini} --> {t_fin}\n{bloque.upper()}\n\n")

  return duracion

def descargar_clip_pixabay(query, archivo):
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
          if os.path.exists(archivo) and os.path.getsize(archivo) > 10000:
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
          "color=c=black:s=1080x1920:d=5",
          archivo,
      ],
      check=True,
      timeout=20,
  )
  return True

def subir_youtube(archivo, titulo, descripcion):
  print("3. Subiendo video a YouTube...", flush=True)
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
      "status": {"privacyStatus": "private"},
  }
  media = MediaFileUpload(archivo, chunksize=-1, resumable=True)
  request = youtube.videos().insert(
      part="snippet,status", body=body, media_body=media
  )
  request.execute()
  print("4. ¡Video subido con exito!", flush=True)

async def main():
  tendencias = obtener_tendencia()
  guion = generar_guion(tendencias)
  segmentos = []
  ancho, alto = ("1080", "1920") if FORMATO == "9:16" else ("1920", "1080")
  estilo_sub = (
      "FontName=DejaVu Sans,FontSize=20,Bold=1,PrimaryColour=&H0000FFFF,"
      "OutlineColour=&H00000000,BorderStyle=1,Outline=3,Alignment=10"
  )

  total = len(guion["escenas"])
  for i, escena in enumerate(guion["escenas"]):
    print(f"2. Procesando escena {i+1}/{total}...", flush=True)
    audio_f = f"a_{i}.mp3"
    srt_f = f"sub_{i}.srt"
    clip_f = f"v_{i}.mp4"
    seg_f = f"s_{i}.mp4"
    dur = await crear_audio_y_subtitulos(escena["texto"], audio_f, srt_f)
    descargar_clip_pixabay(escena["busqueda_ingles"], clip_f)

    filtro = (
        f"scale={ancho}:{alto}:force_original_aspect_ratio=increase,"
        f"crop={ancho}:{alto},subtitles={srt_f}:force_style='{estilo_sub}'"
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
        "aac",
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
          "-c",
          "copy",
          "final.mp4",
      ],
      check=True,
      timeout=60,
  )
  subir_youtube("final.mp4", guion["titulo"], guion["descripcion"])

if __name__ == "__main__":
  asyncio.run(main())
