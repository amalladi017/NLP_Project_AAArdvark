FROM python:3.12-slim

WORKDIR /app
COPY ["LLM inference/aardvark_inference", "/app/aardvark_inference"]
COPY ["LLM workspace/local_inference/worker.py", "/app/worker.py"]

RUN useradd --create-home --shell /usr/sbin/nologin worker
USER worker

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1
ENTRYPOINT ["python3", "/app/worker.py"]
