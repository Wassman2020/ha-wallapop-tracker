ARG BUILD_FROM
FROM $BUILD_FROM
ARG BUILD_VERSION
ENV ADDON_VERSION=${BUILD_VERSION}
RUN apk add --no-cache python3 py3-aiohttp
COPY app/ /app/
WORKDIR /app
CMD ["python3", "-u", "/app/main.py"]
