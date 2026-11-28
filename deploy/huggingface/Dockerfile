# Axiom SQL-Reflex web app as a Docker image. Works on any Docker host
# with ~8 GB RAM (see DEPLOY.md: Oracle Cloud free tier) and as a Hugging
# Face Docker Space (PRO plan): the Space holds only this file and
# README.md. The code is cloned from GitHub at build time, so rebuild
# without cache (Space: Settings -> Factory rebuild) to pick up new commits.

FROM python:3.12-slim

# libgomp1: OpenMP runtime needed by llama.cpp, faiss and torch.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# Spaces run the container as uid 1000.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1
WORKDIR /home/user/app

ARG REPO=https://github.com/SRBaggari/Axiom-SQL-Reflex-v4.git
ARG REF=main
RUN git clone --depth 1 --branch "$REF" "$REPO" .

RUN pip install --no-cache-dir torch==2.15.0 \
        --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements-deploy.txt \
        --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu

# Spider databases, the DeepSeek model (~4 GB), embedder, schema artifacts.
# Set SPIDER_ZIP (a URL) as a build variable if Google Drive is rate-limited.
ARG SPIDER_ZIP=""
RUN SPIDER_ZIP="$SPIDER_ZIP" python deploy/fetch_assets.py

# The container may report the host's CPU count; set AXIOM_THREADS to the
# cores you actually get (2 on a basic Space, 4 on Oracle's free A1 shape).
# More llama.cpp threads than cores makes generation much slower.
ENV AXIOM_HOST=0.0.0.0 \
    PORT=7860 \
    AXIOM_THREADS=2 \
    AXIOM_MODELS=deepseek

EXPOSE 7860
CMD ["python", "web_app.py"]
