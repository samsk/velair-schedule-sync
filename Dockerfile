FROM python:3.12-slim

WORKDIR /app

COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt

# Source is bind-mounted at /app by compose
ENTRYPOINT ["python", "sync.py"]
