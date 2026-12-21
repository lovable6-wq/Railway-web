FROM mcr.microsoft.com/playwright/python:v1.63.0-noble
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY perfectclone perfectclone
RUN mkdir /data && chown pwuser /data
USER pwuser
ENV DB_PATH=/data/data.db
CMD ["sh","-c","uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
