FROM python:3.11-slim

# Install Docker CLI (to run pdf2htmlEX container)
RUN apt-get update && apt-get install -y \
    docker.io \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy requirements and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy worker code
COPY worker.py .

# Run the worker
CMD ["python", "worker.py"]