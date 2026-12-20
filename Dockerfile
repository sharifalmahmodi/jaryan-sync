FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && mkdir -p /data
EXPOSE 8790
CMD ["jaryan", "serve", "--db", "/data/jaryan.db", "--port", "8790"]
