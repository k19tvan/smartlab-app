FROM nginxinc/nginx-unprivileged:1.27-alpine

# Rendered by the image entrypoint with envsubst; override per environment.
ENV CORE_UPSTREAM=core:7474 \
    API_UPSTREAM=core:7474 \
    NGINX_RESOLVER=127.0.0.11 \
    NGINX_ENVSUBST_FILTER=^(CORE_UPSTREAM|API_UPSTREAM|NGINX_RESOLVER)$

COPY frontend/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY frontend/index.html frontend/viewer.css frontend/viewer.js frontend/playback.js frontend/history.js /usr/share/nginx/html/
COPY frontend/assets /usr/share/nginx/html/assets

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
    CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
