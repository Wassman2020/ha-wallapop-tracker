ARG BUILD_FROM
FROM $BUILD_FROM
RUN apk add --no-cache python3 py3-aiohttp
ARG BUILD_VERSION
COPY app/ /app/
RUN echo "${BUILD_VERSION:-dev}" > /app/VERSION
WORKDIR /app
CMD ["python3", "-u", "/app/main.py"]
