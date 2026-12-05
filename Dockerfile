# Demo image: customer chat on / and ops console on /ops, port 8765.
#   docker build -t xindus-wismo .
#   docker run -p 8765:8765 --env-file .env xindus-wismo
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV HOST=0.0.0.0 PORT=8765 PYTHONUNBUFFERED=1
EXPOSE 8765
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8765/api/health')"
CMD ["python", "-m", "wismo.web"]
