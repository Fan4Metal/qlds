FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir waitress==3.0.2 maxminddb==2.8.2 \
    && mkdir /data && touch /data/.volume && chown 1000:1000 /data
COPY monitor.py geography.py geography.js world.json index.html dashboard.js style.css ./
USER 1000:1000
CMD ["python", "-B", "monitor.py"]
