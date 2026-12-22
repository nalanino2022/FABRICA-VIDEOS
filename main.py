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
    return "curiosidades del universo, psicología humana, datos históricos ocultos"


def generar_guion(tendencias):
  if MODO == "SHORT":
    longitud = (
        "un guion viral de unas 280 palabras (casi 2 minutos) dividido en 10"
        " escenas"
    )
  else:
    longitud = (
        "un documental profundo de unas 1600 palabras (más de 10 minutos)"
        " dividido en 25 escenas"
    )

  prompt = f"""
    Eres un experto en retención viral de YouTube y TikTok en español.
    Tendencias actuales: {tendencias}.
    Elige el tema con más potencial de curiosidad o intriga y escribe {longitud}.
    Devuelve SOLO un JSON válido con esta estructura exacta, sin texto extra ni bloques de código:
    {{
      "titulo": "Título llamativo con gancho",
      "descripcion": "Descripción optimizada con hashtags #shorts #curiosidades",
      "escenas": [
        {{"texto": "Frase narrada de la escena 1", "busqueda_ingles": "space galaxy"}}
      ]
    }}
    """
  headers = {
      "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
      "Content-Type": "application/json",
  }
  data = {
      "model": "deepseek/deepseek-r1:free",
      "messages": [{"role": "user", "content": prompt}],
  }
  api_url = H + "openrouter" + ".ai/api/v1/chat/completions"
  r = requests.post(
      api_url,
      headers=headers,
      json=data,
      timeout=120,
  )
  contenido = r.json()["choices"][0]["message"]["content"]
  inicio = contenido.find("{")
  fin = contenido.rfind("}") + 1
  return json.loads(contenido[inicio:fin])


async def crear_audio(texto, archivo):
  communicate = edge_tts.Communicate(texto, VOZ)
  await communicate.save(archivo)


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

  for i, escena in enumerate(guion["escenas"]):
    audio_f = f"a_{i}.mp3"
    clip_f = f"v_{i}.mp4"
    seg_f = f"s_{i}.mp4"
    await crear_audio(escena["texto"], audio_f)
    if not descargar_clip_pixabay(escena["busqueda_ingles"], clip_f):
      descargar_clip_pixabay("abstract background", clip_f)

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
        (
            f"scale={ancho}:{alto}:force_original_aspect_ratio=increase,crop={ancho}:{alto}"
        ),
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
