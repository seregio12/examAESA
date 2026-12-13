import io
import json
import os
import re
from fastapi import FastAPI, File, UploadFile
from fastapi.responses import HTMLResponse
from google import genai
from google.genai import types
from PIL import Image

app = FastAPI()

PROMPT_SISTEMA = """Eres un asistente para un examen tipo test de UAS (categoría abierta A1/A2/A3 y escenarios estándar STS-01/STS-02).
Analiza la imagen de la pantalla captada por la cámara (puede tener reflejos, inclinación o más de una pregunta; céntrate en la pregunta principal).
Lee el enunciado y las opciones (a, b, c, d) si son visibles, y determina qué letra debe seleccionar el usuario para responder correctamente.
Responde SIEMPRE en JSON válido con esta estructura exacta:
{
  "pregunta": "enunciado de la pregunta detectada",
  "letra": "a, b, c o d",
  "respuesta": "texto de la opción correcta y explicación breve"
}
Si no se distingue con claridad, usa "pregunta": "", "letra": "?", "respuesta": "Imagen poco clara"."""

HTML_PAGE = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Consulta en Tiempo Real</title>
  <style>
    body { font-family: system-ui, sans-serif; background: #111; color: #f5f5f5; margin: 0; padding: 16px; }
    .wrap { max-width: 720px; margin: 0 auto; }
    video { width: 100%; border-radius: 12px; background: #000; }
    .controls { display: flex; gap: 10px; margin: 12px 0; flex-wrap: wrap; }
    button { padding: 10px 16px; border: 0; border-radius: 8px; font-size: 15px; cursor: pointer; background: #2563eb; color: #fff; }
    button.sec { background: #333; }
    .card { background: #1c1c1c; border-radius: 12px; padding: 16px; margin-top: 12px; }
    .letra { font-size: 36px; font-weight: 800; color: #22c55e; margin: 4px 0; }
    .muted { color: #aaa; font-size: 14px; }
  </style>
</head>
<body>
  <div class="wrap">
    <h2>Consulta en Tiempo Real</h2>
    <video id="video" autoplay playsinline muted></video>
    <div class="controls">
      <button id="btnSnap" type="button">Consultar ahora</button>
      <button id="btnAuto" type="button" class="sec">Auto (3s): ON</button>
      <button id="btnCam" type="button" class="sec">Cambiar cámara</button>
    </div>
    <div class="card">
      <div class="muted" id="estado">Iniciando cámara...</div>
      <div class="letra" id="letra">-</div>
      <div><strong>Pregunta:</strong> <span id="pregunta">Esperando lectura...</span></div>
      <div style="margin-top:8px;"><strong>Respuesta:</strong> <span id="respuesta">-</span></div>
    </div>
    <canvas id="canvas" style="display:none;"></canvas>
  </div>

  <script>
    const video = document.getElementById("video");
    const canvas = document.getElementById("canvas");
    const estado = document.getElementById("estado");
    const letraEl = document.getElementById("letra");
    const preguntaEl = document.getElementById("pregunta");
    const respuestaEl = document.getElementById("respuesta");
    const btnAuto = document.getElementById("btnAuto");

    let facingMode = "environment";
    let autoEnabled = true;
    let busy = false;

    async function startCamera() {
      try {
        estado.textContent = "Solicitando permiso de cámara...";
        if (video.srcObject) {
          video.srcObject.getTracks().forEach(t => t.stop());
        }
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode, width: { ideal: 1280 }, height: { ideal: 720 } },
          audio: false
        });
        video.srcObject = stream;
        await video.play();
        estado.textContent = "Cámara lista. Apunta a la pregunta...";
      } catch (e) {
        estado.textContent = "Error de cámara: " + (e.message || e);
      }
    }

    async function consultar() {
      if (busy) return;
      if (!video.videoWidth || !video.videoHeight) {
        estado.textContent = "Esperando a que el vídeo tenga imagen...";
        return;
      }

      busy = true;
      estado.textContent = "Enviando imagen a Gemini...";
      try {
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        canvas.getContext("2d").drawImage(video, 0, 0);

        const blob = await new Promise((resolve, reject) => {
          canvas.toBlob(b => b ? resolve(b) : reject(new Error("No se pudo generar JPEG")), "image/jpeg", 0.8);
        });

        const fd = new FormData();
        fd.append("file", blob, "frame.jpg");

        const r = await fetch("/analizar", { method: "POST", body: fd });
        const rawText = await r.text();

        if (!r.ok) {
          throw new Error("HTTP " + r.status + ": " + rawText.slice(0, 200));
        }

        const data = JSON.parse(rawText);
        letraEl.textContent = (data.letra || "?").toUpperCase();
        preguntaEl.textContent = data.pregunta || "No se detectó una pregunta clara";
        respuestaEl.textContent = data.respuesta || "-";
        estado.textContent = data.error ? ("Detalle: " + data.error) : "Actualizado correctamente";
      } catch (e) {
        estado.textContent = "Error: " + (e.message || e);
      } finally {
        busy = false;
      }
    }

    document.getElementById("btnSnap").onclick = consultar;
    document.getElementById("btnCam").onclick = async () => {
      facingMode = facingMode === "environment" ? "user" : "environment";
      await startCamera();
    };
    btnAuto.onclick = () => {
      autoEnabled = !autoEnabled;
      btnAuto.textContent = `Auto (3s): ${autoEnabled ? "ON" : "OFF"}`;
    };

    setInterval(() => {
      if (autoEnabled && !busy) consultar();
    }, 3000);

    startCamera();
  </script>
</body>
</html>
"""


def parsear_json_seguro(texto: str) -> dict:
    limpio = (texto or "").strip()
    limpio = re.sub(r"^```(?:json)?\s*|\s*```$", "", limpio, flags=re.IGNORECASE | re.MULTILINE).strip()
    try:
        return json.loads(limpio)
    except Exception:
        match = re.search(r"\{.*\}", limpio, flags=re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                pass
        return {
            "pregunta": "Lectura sin formato JSON",
            "letra": "?",
            "respuesta": limpio[:300] or "Sin respuesta",
        }


@app.get("/", response_class=HTMLResponse)
def index():
    return HTML_PAGE


@app.post("/analizar")
async def analizar(file: UploadFile = File(...)):
    try:
        api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
        if not api_key:
            return {"pregunta": "", "letra": "!", "respuesta": "Falta GEMINI_API_KEY en las variables de Render"}

        client = genai.Client(api_key=api_key)

        raw = await file.read()
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        if img.width > 1280:
            h = int(img.height * (1280 / img.width))
            img = img.resize((1280, h))

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)

        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
          contents=[
                types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"),
                "Identifica la pregunta y dime la letra y respuesta correctas.",
            ],
            config=types.GenerateContentConfig(
                system_instruction=PROMPT_SISTEMA,
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        return parsear_json_seguro(resp.text)
    except Exception as exc:
        print(f"[ERROR /analizar]: {exc!r}")
        return {
            "pregunta": "",
            "letra": "!",
            "respuesta": "Error al consultar Gemini",
            "error": str(exc)[:220],
        }
