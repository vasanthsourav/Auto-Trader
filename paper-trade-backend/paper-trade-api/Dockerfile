FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_PROFILE=selfhost \
    ITB_SCRIPMASTER_PATH=/data/ScripMaster.csv TZ=Asia/Kolkata
RUN apt-get update && apt-get install -y --no-install-recommends curl tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN chmod +x docker-entrypoint.sh
EXPOSE 3032
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["python", "main.py"]
