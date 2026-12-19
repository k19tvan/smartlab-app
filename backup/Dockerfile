FROM python:3.12-slim
COPY backup/snapshot.py /opt/snapshot.py
USER 10001:10001
ENTRYPOINT ["python", "-B", "/opt/snapshot.py"]
