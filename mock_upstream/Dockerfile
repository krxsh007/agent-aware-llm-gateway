FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir fastapi uvicorn[standard] tiktoken

COPY mock_upstream /app/mock_upstream

EXPOSE 8001
CMD ["uvicorn", "mock_upstream.server:app", "--host", "0.0.0.0", "--port", "8001"]
