FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    O2_READER=vlm

WORKDIR /app
COPY . /app

# 运行期需要：OPENAI_BASE_URL / OPENAI_API_KEY / O2_MODEL（或挂载的 config 覆盖）
# 输入只读挂载到 /inputs，产物写 /outputs
VOLUME ["/inputs", "/outputs"]
ENTRYPOINT ["/bin/bash", "/app/run.sh"]
