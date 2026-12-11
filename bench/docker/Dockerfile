# syntax=docker/dockerfile:1
# Образ для финального контейнерного прогона bench.
# Пиновать digest базы и версию hermes перед финальной серией.
FROM python:3.12-slim-bookworm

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

# Hermes: перед финалом заменить на pinned install (commit/tag + проверка версии).
# Пример: pip install "hermes-agent==<version>" или install script с pinned ref.
ARG HERMES_PIP_SPEC="hermes-agent"
RUN python -m pip install --no-cache-dir "${HERMES_PIP_SPEC}"

WORKDIR /repo
COPY bench/docker/entrypoint.sh /usr/local/bin/bench-entrypoint
COPY bench/docker/app-exec /usr/local/bin/app-exec
RUN chmod +x /usr/local/bin/bench-entrypoint /usr/local/bin/app-exec

ENTRYPOINT ["/usr/local/bin/bench-entrypoint"]
CMD ["python3", "bench/series.py", "--profile", "deepseek", "--jobs", "1", "--isolation", "container", "--agent-user", "agent", "--grader-app-user", "app"]
