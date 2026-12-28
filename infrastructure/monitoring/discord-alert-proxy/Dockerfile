# Build stage
FROM python:3.13-slim AS builder

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Runtime stage
FROM python:3.13-slim AS runtime

LABEL org.opencontainers.image.source="https://github.com/mithr4ndir/k8s-argocd"
LABEL org.opencontainers.image.description="AlertManager to Discord themed-embed proxy"
LABEL org.opencontainers.image.licenses="MIT"

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# The base image lags Debian security updates by days to weeks, and Trivy fails
# the build on any HIGH with a fix available (every run from 2026-11-09 on).
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# The runtime never installs anything. pip vendors its own urllib3 and msgpack,
# and in python:3.13-slim (pip 26.2.2, 2026-12-13) those gave Trivy 5 HIGH
# findings. Remove pip from the venv, the system interpreter and ensurepip.
# PATH puts the venv first, so name each interpreter explicitly.
RUN /opt/venv/bin/python -m pip uninstall -y -q pip \
    && /usr/local/bin/python -m pip uninstall -y -q --root-user-action=ignore pip \
    && rm -f /usr/local/lib/python3*/ensurepip/_bundled/*.whl

RUN groupadd -g 10001 appuser \
    && useradd -u 10001 -g 10001 -m -s /usr/sbin/nologin appuser

WORKDIR /app
COPY proxy.py /app/proxy.py
RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 9095

CMD ["python", "/app/proxy.py"]
