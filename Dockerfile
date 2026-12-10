FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY jf2fliks ./jf2fliks

ENV PYTHONUNBUFFERED=1 DATA_DIR=/data
VOLUME /data
EXPOSE 8080
ENTRYPOINT ["python", "-m", "jf2fliks"]
CMD ["shim"]
