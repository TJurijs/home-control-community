FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME_BIND=0.0.0.0 HOME_DATA_DIR=/home/dashboard/data
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY network_dashboard/ network_dashboard/
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 dashboard \
    && install -d -m 0700 -o dashboard -g dashboard /home/dashboard/data
USER dashboard
WORKDIR /home/dashboard
EXPOSE 8080
ENTRYPOINT ["python", "-m", "network_dashboard"]
CMD ["demo"]
