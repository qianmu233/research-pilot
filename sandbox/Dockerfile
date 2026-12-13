ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg MPLCONFIGDIR=/tmp/matplotlib OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
RUN pip install --no-cache-dir numpy==2.2.6 pandas==2.3.3 matplotlib==3.10.8 openpyxl==3.1.5
COPY analyze.py probe.py /opt/
USER 65532:65532
ENTRYPOINT ["/usr/bin/timeout", "--signal=KILL", "20s", "python", "-I"]
