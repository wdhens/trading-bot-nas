ARG BUILD_FROM=python:3.12-slim-bookworm
FROM ${BUILD_FROM}
RUN pip install --no-cache-dir "x402[evm,requests]==2.30.0"
COPY agent.py contribute.py run.py /app/
ENV PYTHONUNBUFFERED=1
CMD ["python3", "/app/run.py"]
