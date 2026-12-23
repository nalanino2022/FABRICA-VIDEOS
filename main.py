import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import re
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
  # Mejores horas en UTC (en invierno España son las 13:00, 15:00, 17:00, 19:00, 20:30 y 22:00)
  mejores_slots_utc = [(12, 0), (14, 0), (16, 0), (18, 0), (19, 30), (21, 0)]

  for h_pub, m_pub in mejores_slots_utc:
    candidata = ahora_utc.replace(
        hour=h_pub, minute=m_pub, second=0, microsecond=0
    )
    # Dejamos al menos 30 minutos de margen desde ahora
    if candidata > ahora_utc + timedelta(minutes=30):
      return candidata.strftime("%Y-%m-%dT%H:%M:%SZ")

  # Si ya pasaron las 22:00, lo programa para las 13:00 de mañana (nunca a las 00:00)
  manana = (ahora_utc + timedelta(days=1)).replace(
      hour=12, minute=0, second=0, microsecond=0
  )
  return manana.strftime("%Y-%m-%dT%H:%M:%SZ")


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
    REGLAS OBLIGATORIAS:
    - Escena 1: Gancho brutal en 3 segundos (prohibido saludar).
    - Cada escena debe ser UNA sola frase clara y cerrada con punto final.
    - Para cada escena dame DOS versiones de la misma frase:
      1) "texto_pantalla": escrita normal y elegante (con cifras y siglas reales como "AP-9", "150", "IA").
      2) "texto_voz": exactamente la misma frase pero con siglas y números escritos con letras tal como se pronuncian en español (ej. "a pe nueve", "ciento cincuenta", "inteligencia artificial").
    - Última escena: Giro final o pregunta para provocar comentarios.
    Escribe {longitud}.
    Devuelve SOLO un JSON válido con esta estructura exacta, sin texto extra:
    {{
      "titulo": "Título irresistible con curiosidad",
      "descripcion": "Descripción corta con hashtags #shorts #curiosidades #viral",
      "escenas": [
        {{"texto_pantalla": "La autopista AP-9 esconde un secreto.", "texto_voz": "La autopista a pe nueve esconde un secreto.", "busqueda_ingles": "highway night mystery"}}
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


def limpiar_para_voz(texto):
  texto = re.sub(r"([A-Za-zÁÉÍÓÚÑáéíóúñ])-?(\d+)", r"\1 \2", texto)
  texto = re.sub(
      r"\b([A-ZÁÉÍÓÚÑ]{2,5})\b", lambda m: " ".join(m.group(1)), texto
  )
  return texto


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
  print("2. Grabando narracion natural con anclaje real...", flush=True)
  frases_voz = [
      limpiar_para_voz(e.get("texto_voz") or e.get("texto", ""))
      for e in escenas
  ]
  frases_pantalla = [
      (e.get("texto_pantalla") or e.get("texto", "")).strip() for e in escenas
  ]
  texto_completo_voz = " ".join(frases_voz)

  communicate = edge_tts.Communicate(texto_completo_voz, VOZ, rate="+6%")
  marcas = []
  with open(audio_total, "wb") as f:
    async for chunk in communicate.stream():
      if chunk["type"] == "audio":
        f.write(chunk["data"])
      elif chunk["type"] == "SentenceBoundary":
        marcas.append(chunk)

  dur_total = obtener_duracion(audio_total)
  if dur_total < 10:
    raise RuntimeError("Error: el audio completo quedo demasiado corto.")

  def fmt_tiempo(seg):
    h, m, s = int(seg // 3600), int((seg % 3600) // 60), int(seg % 60)
    ms = int((seg - int(seg)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

  # Anclamos cada frase de pantalla a la marca real SentenceBoundary de Microsoft (cero retraso acumulado)
  idx_srt = 1
  with open(srt_total, "w", encoding="utf-8") as f:
    if len(marcas) == len(frases_pantalla):
      for m, f_pant in zip(marcas, frases_pantalla):
        t_ini = m["offset"] / 10_000_000
        d_m = m["duration"] / 10_000_000
        palabras = f_pant.split()
        bloques = [
            " ".join(palabras[i : i + 2]) for i in range(0, len(palabras), 2)
        ] or [f_pant]
        paso = d_m / len(bloques)
        for j, b in enumerate(bloques):
          ini_b = t_ini + j * paso
          fin_b = min(t_ini + (j + 1) * paso, dur_total)
          f.write(
              f"{idx_srt}\n{fmt_tiempo(ini_b)} -->"
              f" {fmt_tiempo(fin_b)}\n{b.upper()}\n\n"
          )
          idx_srt += 1
      duraciones_escenas = [
          max(1.5, m["duration"] / 10_000_000) for m in marcas
      ]
      factor = dur_total / sum(duraciones_escenas)
      duraciones_escenas = [d * factor for d in duraciones_escenas]
    else:
      # Plan B si el numero de marcas difiere: repartimos sobre las marcas reales disponibles
      t_cursor = 0.0
      pesos_escena = [len(fv) + 5 for fv in frases_voz]
      suma_escenas = sum(pesos_escena) or 1
      duraciones_escenas = [(p / suma_escenas) * dur_total for p in pesos_escena]
      for f_pant, dur_esc in zip(frases_pantalla, duraciones_escenas):
        palabras = f_pant.split()
        bloques = [
            " ".join(palabras[i : i + 2]) for i in range(0, len(palabras), 2)
        ] or [f_pant]
        paso = dur_esc / len(bloques)
        for j, b in enumerate(bloques):
          ini_b = t_cursor + j * paso
          fin_b = min(t_cursor + (j + 1) * paso, dur_total)
          f.write(
              f"{idx_srt}\n{fmt_tiempo(ini_b)} -->"
              f" {fmt_tiempo(fin_b)}\n{b.upper()}\n\n"
          )
          idx_srt += 1
        t_cursor += dur_esc

  return duraciones_escenas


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


def subir_youtube(archivo, titulo, descripcion):
  fecha_programada = calcular_hora_publicacion()
  print(
      f"5. Subiendo y programando video para {fecha_programada}...", flush=True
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
  print("6. ¡Video subido y programado con exito!", flush=True)


async def main():
  tendencias = obtener_tendencia()
  guion = generar_guion(tendencias)
  escenas = guion["escenas"]
  duraciones = await generar_narracion_completa(
      escenas, "voz_total.mp3", "subs_total.srt"
  )

  segmentos = []
  ancho, alto = ("1080", "1920") if FORMATO == "9:16" else ("1920", "1080")
  total = len(escenas)

  for i, (escena, dur) in enumerate(zip(escenas, duraciones)):
    print(f"3. Preparando clip {i+1}/{total}...", flush=True)
    clip_f, seg_f = f"v_{i}.mp4", f"s_{i}.mp4"
    descargar_clip_pixabay(escena["busqueda_ingles"], clip_f, ancho, alto)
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
        f"{dur:.2f}",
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

  estilo_sub = (
      "FontName=DejaVu Sans,FontSize=13,Bold=1,PrimaryColour=&H0000FFFF,"
      "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Alignment=2,MarginV=55"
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
      timeout=120,
  )

  revisar_video("final.mp4")
  subir_youtube("final.mp4", guion["titulo"], guion["descripcion"])


if __name__ == "__main__":
  asyncio.run(main())
