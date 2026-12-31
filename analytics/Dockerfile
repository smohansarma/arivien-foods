FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/analytics

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY schema.sql sync_service.py ./

EXPOSE 8050

CMD ["python", "-Bu", "sync_service.py"]
