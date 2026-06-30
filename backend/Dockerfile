FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates libssl-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy the whole package first so the editable install can discover `app`.
COPY . .
# Include the gemini extra so AI_PROVIDER=gemini works in-container (e.g. the
# telegram-bot service); the SDK is unused under the default AI_PROVIDER=mock.
RUN pip install --upgrade pip && pip install -e ".[dev,gemini]"

EXPOSE 8000
# Compose overrides this to run migrations first; this is the plain default.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
