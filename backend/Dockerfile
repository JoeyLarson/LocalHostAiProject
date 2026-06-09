# Backend image: FastAPI app served by Uvicorn.
# Build context is ./backend (see docker-compose.yml). CLAUDE.md is NOT copied in
# — it lives at the repo root and is mounted as a volume at runtime (CLAUDE_MD_PATH),
# so the agents pick up edits on container restart (ARCHITECTURE.md §9).
FROM python:3.11-slim

WORKDIR /app

# Install dependencies first so this layer is cached across code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application code.
COPY . .

EXPOSE 3000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "3000"]
