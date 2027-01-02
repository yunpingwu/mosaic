FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk libreoffice-writer libreoffice-impress libreoffice-calc && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /opt/sandbox/
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: --require-hashes -r /opt/sandbox/requirements.txt
RUN mkdir /input /output
COPY launcher.py /opt/sandbox/
USER 65534:65534
WORKDIR /output
ENTRYPOINT ["python", "-I", "-B", "/opt/sandbox/launcher.py"]
