FROM python:3.12-alpine
RUN apk add --no-cache docker-cli
WORKDIR /service
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . /service/ExecutionService
ENV WORKSPACE_STATE_DB=/data/sessions.sqlite3
EXPOSE 9000
# One worker: lifecycle calls and the sweeper share one serialization lock.
CMD ["uvicorn", "ExecutionService.main:app", "--host", "0.0.0.0", "--port", "9000", "--workers", "1"]
