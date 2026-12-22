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

MODO = "SHORT"  # Cambia a "LARGO" para vídeos horizontales de +10 min
VOZ = "es-ES-AlvaroNeural"
H = "https://"

def obtener_tendencia():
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
  if MODO == "SHORT":
    longitud = (
        "un guion ultra-viral de unas 260 palabras (unos 90-120 segundos)"
        " dividido en 12 escenas cortas y dinámicas"
    )
  else:
    longitud = (
        "un documental magnético de unas 1600 palabras (más de 10 minutos)"
        " dividido en 25 escenas"
    )

  prompt = f"""
    Eres un guionista experto en vídeos virales de millones de visitas en YouTube y TikTok en español.
    Tendencias hoy en España: {tendencias}.
    Elige el tema con mayor potencial viral (o mezcla una tendencia con curiosidad extrema, misterio o psicología).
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
      "deepseek/deepseek-chat-v3-0324:free",
      "deepseek/deepseek-r1-0528:free",
      "openrouter/free",
  ]
  api_url = H + "openrouter" + ".ai/api/v1/chat/completions"

  for modelo in modelos_gratis:
    data = {
        "model": modelo,
        "messages": [{"role": "user", "content": prompt}],
    }
    r = requests.post(api_url, headers=headers, json=data, timeout=120)
    resp_json = r.json()
    if "choices" in resp_json:
      contenido = resp_json["choices"][0]["message"]["content"]
      inicio = contenido.find("{")
      fin = contenido.rfind("}") + 1
      if inicio != -1 and fin > inicio:
        return json.loads(contenido[inicio:fin])
    else:
      print(f"Aviso con {modelo}:", resp_json)

  raise RuntimeError(
      "Ningún modelo gratuito respondió a tiempo; reintenta en unos minutos."
  )

async def crear_audio_y_subtitulos(texto, audio_f, srt_f):
  communicate = edge_tts.Communicate(texto, VOZ)
  submaker = edge_tts.SubMaker()
  with open(audio_f, "wb") as f:
    async for chunk in communicate.stream():
      if chunk["type"] == "audio":
        f.write(chunk["data"])
      elif chunk["type"] == "WordBoundary":
        submaker.feed(chunk)
  with open(srt_f, "w", encoding="utf-8") as f:
    f.write(submaker.get_srt())

def descargar_clip_pixabay(query, archivo):
  key = os.environ["PIXABAY_API_KEY"]
  q = urllib.parse.quote(query)
  url = f"{H}pixabay" + f".com/api/videos/?key={key}&q={q}&per_page=3"
  r = requests.get(url, timeout=20).json()
  if r.get("hits"):
    videos = r["hits"][0]["videos"]
    link = videos.get("medium", {}).get("url") or videos.get("small", {}).get(
        "url"
    )
    if link:
      with open(archivo, "wb") as f:
        f.write(requests.get(link, timeout=60).content)
      return True
  return False

def subir_youtube(archivo, titulo, descripcion):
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

async def main():
  tendencias = obtener_tendencia()
  guion = generar_guion(tendencias)
  segmentos = []
  ancho, alto = ("1080", "1920") if MODO == "SHORT" else ("1920", "1080")
  estilo_sub = (
      "FontName=Arial,FontSize=22,Bold=1,PrimaryColour=&H0000FFFF,"
      "OutlineColour=&H00000000,BorderStyle=1,Outline=3,Alignment=10"
  )

  for i, escena in enumerate(guion["escenas"]):
    audio_f = f"a_{i}.mp3"
    srt_f = f"sub_{i}.srt"
    clip_f = f"v_{i}.mp4"
    seg_f = f"s_{i}.mp4"
    await crear_audio_y_subtitulos(escena["texto"], audio_f, srt_f)
    if not descargar_clip_pixabay(escena["busqueda_ingles"], clip_f):
      descargar_clip_pixabay("abstract dark background", clip_f)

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
        "-vf",
        filtro,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-c:a",
        "aac",
        "-shortest",
        seg_f,
    ]
    subprocess.run(cmd, check=True)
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
  )
  subir_youtube("final.mp4", guion["titulo"], guion["descripcion"])

if __name__ == "__main__":
  asyncio.run(main())
