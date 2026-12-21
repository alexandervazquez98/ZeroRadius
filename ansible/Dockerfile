# Automation runner (#274): ansible-core + ansible-runner behind a small
# internal HTTP service. Credentials never enter the image: they arrive per
# run in the request body and live only in the tmpfs /run/zr-ansible.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/opt/zr

WORKDIR /opt/zr

COPY requirements.txt requirements.yml /opt/zr/
RUN pip install -r requirements.txt \
    && ansible-galaxy collection install -r requirements.yml \
        -p /usr/share/ansible/collections \
    && rm -rf /root/.ansible

COPY zr_runner /opt/zr/zr_runner
COPY collections /opt/zr/collections
COPY playbooks /opt/zr/playbooks

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin zrrunner

USER 10001:10001
EXPOSE 8890
CMD ["python", "-m", "zr_runner"]
