# DORIAFINDER

Herramienta web para analizar transmisiones Gosh mediante Gemini y localizar momentos por descripción. No ofrece edición, recorte ni descarga de clips.

## Configuración en Render

1. Crea un Web Service desde este repositorio.
2. Render detectará `render.yaml` (o configura manualmente `pip install -r requirements.txt` y `uvicorn app:app --host 0.0.0.0 --port $PORT`).
3. En Environment añade `GEMINI_API_KEY` con tu clave privada de Google AI Studio.
4. `GEMINI_MODEL` es opcional; por defecto `gemini-2.5-flash`.
5. El servidor necesita FFmpeg instalado. En Render, si la imagen Python no lo incluye, usa un Dockerfile con FFmpeg o un entorno que lo proporcione.

## Funcionamiento

- Acepta URLs HTTP(S) de dominios Gosh permitidos.
- Divide el flujo internamente en bloques de 15 minutos y los envía a Gemini como videos.
- Permite hacer preguntas y devuelve tiempos relativos a la transmisión completa.
- Los archivos subidos a Gemini y la sesión en memoria tienen vida limitada; esta primera versión no conserva análisis después de reiniciar el servicio.

## Límites y notas

- La transmisión debe ser accesible desde Render y permanecer disponible durante el análisis.
- El análisis de 8 horas puede tardar bastante y consumir cuota de Gemini.
- La API Files de Gemini tiene retención temporal; esta versión no implementa base de datos ni almacenamiento permanente.
- La aplicación no garantiza resultados perfectos: comprueba los tiempos devueltos con la transmisión original.
- Para producción se recomienda añadir cola de trabajos persistente, autenticación, almacenamiento externo y limpieza de archivos Gemini.
