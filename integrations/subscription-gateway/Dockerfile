FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi uvicorn requests
COPY gateway.py marzban_device_client.py ./
ENV PORT=8080 TRUST_PROXY=1 PROXY_HOPS=1
CMD ["sh", "-c", "uvicorn gateway:app --host 0.0.0.0 --port ${PORT}"]
