# PDF to HTML Worker

Worker that processes `pdf_to_html` jobs from the database by converting PDFs to HTML using pdf2htmlEX.

## Setup

1. Install dependencies:
pip install -r requirements.txt

2. Configure environment variables in `.env`:

3. Build the pdf2htmlEX Docker image:
docker build -f docker/Dockerfile.bookworm -t pdf2htmlex:latest 

4. Run the worker:
python worker.py

## Docker Setup
To run everything in Docker:

docker-compose upThe worker will:
- Poll the database every 5 seconds for `pdf_to_html` jobs
- Use CAS (Compare-And-Swap) to lock jobs atomically
- Convert PDFs to HTML using pdf2htmlEX in Docker
- Update job status to `done` with HTML result or `failed` with error