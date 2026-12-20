FROM python:3.15.3-slim-trixie

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY --chmod=755 ./washerbot.py /app/washerbot.py

# Healthy while the plug keeps being read successfully
# (allowed age: 2 x INTERVAL + 5 minutes).
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD [ "python3", "/app/washerbot.py", "--healthcheck" ]

ENTRYPOINT [ "python3", "-u", "/app/washerbot.py" ]
