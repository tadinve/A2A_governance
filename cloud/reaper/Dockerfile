# Cloud Run Job a2a-reaper: deletes the deployments that bill while idle.
# Two libraries, pinned to the versions in cloud/uv.lock.
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir google-auth==2.63.7 requests==2.34.2
COPY cloud/reaper/reaper.py /app/reaper.py
CMD ["python", "/app/reaper.py"]
