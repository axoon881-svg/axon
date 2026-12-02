# AI Factory: website + client portal + owner dashboard in one image.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY factory ./factory
COPY site ./site
COPY scripts ./scripts

# data/ (database, site secret) and businesses/ (agents, files) live in volumes, never in the image
RUN mkdir -p data businesses && useradd --create-home factory && chown -R factory /app
USER factory

EXPOSE 8080
CMD ["python", "-m", "factory.site_app"]
