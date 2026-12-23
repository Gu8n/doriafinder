import os
import re
import json
import uuid
import shutil
import asyncio
import tempfile
import subprocess
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

APP_DIR = Path(__file__).parent
DATA_DIR = Path(os.getenv("DORIAFINDER_DATA", "/tmp/doriafinder"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
MAX_HOURS = 8
SEGMENT_SECONDS = 900  # 15-minute internal analysis chunks
ALLOWED_HOSTS = {
    "gosh.com", "www.gosh.com", "gosh6.app", "video.gosh6.app",
    "go1.sh"
}

app = FastAPI(title="DORIAFINDER", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

jobs = {}
sessions = {}
jobs_lock = asyncio.Lock()

class StartRequest(BaseModel):
    url: str = Field(min_length=10, max_length=3000)
    hours: float = Field(default=8, gt=0, le=8)

class AskRequest(BaseModel):
    session_id: str
    question: str = Field(min_length=4, max_length=1200)

def check_url(url: str):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(400, "Introduce una URL HTTP o HTTPS válida.")
    host = parsed.hostname.lower()
    if not any(host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_HOSTS):
        raise HTTPException(400, "Por seguridad, solo se aceptan enlaces de dominios Gosh autorizados.")
    return url

def ffmpeg_path():
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("FFmpeg no está instalado en el servidor. Añade FFmpeg al entorno de Render.")
    return path

def client():
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("Falta configurar GEMINI_API_KEY en las variables de entorno de Render.")
    return genai.Client(api_key=key)

def safe_error(exc):
    msg = str(exc)
    if len(msg) > 500:
        msg = msg[:500] + "…"
    return msg

async def run_cmd(args):
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode("utf-8", "ignore")[-1200:] or "FFmpeg no pudo procesar la transmisión.")

async def process_job(job_id, url, hours):
    job = jobs[job_id]
    workdir = DATA_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        job["status"] = "processing"
        job["message"] = "Conectando con la transmisión…"
        total_seconds = int(hours * 3600)
        # HLS is read by FFmpeg; chunks are temporary analysis inputs, not user downloads.
        for start in range(0, total_seconds, SEGMENT_SECONDS):
            duration = min(SEGMENT_SECONDS, total_seconds - start)
            chunk_index = start // SEGMENT_SECONDS
            out = workdir / f"part_{chunk_index:03d}.mp4"
            job["message"] = f"Preparando bloque {chunk_index + 1}…"
            await run_cmd([
                ffmpeg_path(), "-y", "-loglevel", "error",
                "-rw_timeout", "20000000", "-i", url,
                "-ss", str(start), "-t", str(duration),
                "-map", "0:v:0?", "-map", "0:a:0?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
                str(out)
            ])
            if not out.exists() or out.stat().st_size < 10000:
                raise RuntimeError(f"No se pudo obtener contenido del bloque {chunk_index + 1}. Verifica que el M3U8 siga activo y sea accesible desde Render.")
            job["message"] = f"Enviando bloque {chunk_index + 1} a Gemini…"
            c = client()
            uploaded = await asyncio.to_thread(
                c.files.upload, file=str(out), config={"display_name": f"doriafinder-{job_id}-{chunk_index}"}
            )
            # Wait until Gemini finishes processing the video.
            for _ in range(60):
                state = getattr(uploaded, "state", None)
                state_name = getattr(state, "name", str(state)).upper() if state else "ACTIVE"
                if "ACTIVE" in state_name:
                    break
                if "FAILED" in state_name:
                    raise RuntimeError(f"Gemini no pudo procesar el bloque {chunk_index + 1}.")
                await asyncio.sleep(5)
                uploaded = await asyncio.to_thread(c.files.get, name=uploaded.name)
            else:
                raise RuntimeError("Gemini tardó demasiado en preparar un bloque de video.")
            job["segments"].append({
                "index": chunk_index,
                "offset": start,
                "duration": duration,
                "file_name": uploaded.name,
                "uri": uploaded.uri,
                "mime_type": uploaded.mime_type or "video/mp4"
            })
            job["progress"] = min(95, round((start + duration) / total_seconds * 95))
            # Remove local temporary segment; Gemini retains the uploaded file for its Files lifetime.
            try:
                out.unlink()
            except OSError:
                pass

        sessions[job_id] = {
            "url": url,
            "hours": hours,
            "segments": job["segments"],
            "history": [],
            "created": asyncio.get_running_loop().time()
        }
        job["status"] = "ready"
        job["progress"] = 100
        job["message"] = "Transmisión preparada. Ya puedes hacer preguntas sobre sus momentos."
    except Exception as exc:
        job["status"] = "error"
        job["message"] = safe_error(exc)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

@app.get("/", response_class=HTMLResponse)
async def home():
    return (APP_DIR / "static" / "index.html").read_text(encoding="utf-8")

@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY")),
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "max_hours": MAX_HOURS
    }

@app.post("/api/analyze")
async def analyze(req: StartRequest):
    check_url(req.url)
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "id": job_id, "status": "queued", "progress": 0,
        "message": "Solicitud recibida…", "segments": []
    }
    asyncio.create_task(process_job(job_id, req.url, req.hours))
    return {"job_id": job_id}

@app.get("/api/status/{job_id}")
async def status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "No se encontró ese análisis.")
    return {k: v for k, v in job.items() if k != "segments"} | {"blocks_ready": len(job["segments"])}

@app.post("/api/ask")
async def ask(req: AskRequest):
    session = sessions.get(req.session_id)
    if not session:
        raise HTTPException(404, "El análisis no está disponible. Inicia el análisis de la transmisión.")
    c = client()
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    results = []
    for segment in session["segments"]:
        offset = segment["offset"]
        prompt = f"""Analiza este bloque de una transmisión en directo. El bloque empieza en el segundo {offset} de la transmisión completa.
Pregunta del usuario: {req.question}

Busca únicamente evidencias visibles/audibles relevantes. Devuelve los momentos con:
- inicio y final en segundos RELATIVOS A ESTE BLOQUE
- una breve descripción de lo que ocurre
- confianza: alta, media o baja
Si no aparece el acontecimiento, responde exactamente NO_ENCONTRADO.
No inventes momentos ni timestamps. Si hay varios, devuelve todos los relevantes.
Formato JSON: {{ "moments": [{{"start": 0, "end": 20, "description": "...", "confidence": "alta"}}] }}"""
        try:
            response = await asyncio.to_thread(
                c.models.generate_content,
                model=model,
                contents=[
                    types.Part.from_uri(file_uri=segment["uri"], mime_type=segment["mime_type"]),
                    prompt
                ],
                config=types.GenerateContentConfig(temperature=0.1)
            )
            raw = response.text or ""
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                continue
            data = json.loads(match.group(0))
            for item in data.get("moments", []):
                try:
                    start = max(0, int(float(item.get("start", 0)))) + offset
                    end = max(start, int(float(item.get("end", start - offset)))) + offset
                    results.append({
                        "start_seconds": start,
                        "end_seconds": end,
                        "start": fmt_time(start),
                        "end": fmt_time(end),
                        "description": str(item.get("description", "Momento encontrado")),
                        "confidence": str(item.get("confidence", "media"))
                    })
                except (ValueError, TypeError):
                    pass
        except Exception as exc:
            raise HTTPException(502, f"Error consultando Gemini: {safe_error(exc)}")
    results.sort(key=lambda x: x["start_seconds"])
    session["history"].append({"question": req.question, "results": results})
    return {"question": req.question, "moments": results, "count": len(results)}

def fmt_time(seconds):
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
