FROM python:3.12-slim-bookworm
WORKDIR /app
COPY src/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && mkdir -p /app/certs \
    && python -c "import urllib.request; urllib.request.urlretrieve('https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem','/app/certs/global-bundle.pem')" \
    && chmod 644 /app/certs/global-bundle.pem
COPY src/navigan /app/navigan
RUN chmod -R a+rX /app/navigan
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
USER 10001:10001
ENTRYPOINT ["python", "-m", "navigan.modules.migration_management.validation_worker"]
