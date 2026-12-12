# syntax=docker/dockerfile:1
# Образ для финального контейнерного прогона bench.
# Пиновать digest базы и версию hermes перед финальной серией.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates git lsof util-linux iproute2 procps \
  && rm -rf /var/lib/apt/lists/*

# Пользователи: agent запускает hermes, app запускает код агента под grader'ом.
# judge — группа/пользователь для чтения graders; root — оркестратор (run.py/entrypoint).
RUN useradd -r -m -s /usr/sbin/nologin -U judge && \
    useradd -r -m -s /usr/sbin/nologin -U agent && \
    useradd -r -m -s /usr/sbin/nologin -U app

# Hermes: pinned к той же версии/коммиту, что и на хосте.
# pip install git+... запрещён самим пакетом; клонируем pinned ref и ставим локально.
ARG HERMES_REPO=https://github.com/NousResearch/hermes-agent.git
ARG HERMES_REF=7b3c7aef31da73aabab0aa7fd15fdfe7c838834e
ENV HERMES_REF=${HERMES_REF} \
    BENCH_HERMES_REF=${HERMES_REF}
COPY bench/docker/constraints.txt /tmp/constraints.txt
RUN git init /opt/hermes-agent     && cd /opt/hermes-agent     && git remote add origin "${HERMES_REPO}"     && git fetch --depth 1 origin "${HERMES_REF}"     && git checkout FETCH_HEAD     && HERMES_NIX_BUILD=1 python -m pip install --no-cache-dir -c /tmp/constraints.txt .


WORKDIR /repo
COPY bench/docker/entrypoint.sh /usr/local/bin/bench-entrypoint
COPY bench/docker/app-exec /usr/local/bin/app-exec
RUN chmod +x /usr/local/bin/bench-entrypoint /usr/local/bin/app-exec

ENTRYPOINT ["/usr/local/bin/bench-entrypoint"]
# По умолчанию ничего платного не запускаем.
CMD ["python3", "--version"]
