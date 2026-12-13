FROM python:3.11-slim

WORKDIR /app

COPY requirements-api.txt requirements-api.lock ./

RUN pip install --no-cache-dir -r requirements-api.lock -r requirements-api.txt

COPY . .

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn src.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
