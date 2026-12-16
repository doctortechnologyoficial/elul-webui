FROM python:3.12-alpine

WORKDIR /app
COPY server.py index.html /app/

ENV ELUL_PORT=8787
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8787/health || exit 1

CMD ["python3", "server.py"]
