FROM python:3.11-slim

WORKDIR /app

# Install dependencies first for better caching
COPY server/requirements.txt ./server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

COPY server/app.py ./server/app.py

# Persistent storage for uploads + config lives under /data
ENV CLOUDESTORE_HOME=/data/CloudedStore
ENV CLOUDESTORE_HOST=0.0.0.0
ENV CLOUDESTORE_PORT=8000

EXPOSE 8000
VOLUME ["/data"]

CMD ["python", "server/app.py"]
