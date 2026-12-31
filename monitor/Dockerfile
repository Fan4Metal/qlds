FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir waitress==3.0.2 maxminddb==2.8.2 tzdata==2026.6 \
    && mkdir /data && touch /data/.volume && chown 1000:1000 /data
COPY bootstrap.py monitor.py health.py history.py notify.py commands.py plans.py geography.py geography.js world.json index.html english.js i18n.js chart.js dashboard.js player.js filter.js statistics.js attack.js telegram.js create.js edit.js rules.js geoblock.js upkeep.js log.js people.js whitelist.js host.js plan.js say.js style.css favicon.svg ./
# Large GROUP BY queries can spill to disk. The root filesystem is read-only.
ENV SQLITE_TMPDIR=/data
USER 1000:1000
CMD ["python", "-B", "monitor.py"]
