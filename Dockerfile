FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# Remote/hosted mode for MCP marketplaces and high-volume agent callers.
ENV MCP_TRANSPORT=streamable-http \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000 \
    HL_API_BASE=https://hirelocksmiths.com

EXPOSE 8000
CMD ["python", "server.py"]
