ARG PYTHON_IMAGE=python:3.14-alpine
FROM ${PYTHON_IMAGE}
COPY invoice_relay.py /app/invoice_relay.py
USER 1000:1000
ENTRYPOINT ["python3", "-IB", "/app/invoice_relay.py"]
