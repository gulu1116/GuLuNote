FROM python:3.12.8-slim
RUN apt-get update && apt-get install -y --no-install-recommends iptables && rm -rf /var/lib/apt/lists/*
COPY deploy/lan_network.py /app/lan_network.py
ENTRYPOINT ["python", "/app/lan_network.py"]
