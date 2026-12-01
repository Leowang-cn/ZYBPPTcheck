FROM mcr.microsoft.com/playwright/python:v1.65.2-noble
ARG APT_MIRROR=
ARG PIP_INDEX_URL=
USER root
RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|http://archive.ubuntu.com/ubuntu/|$APT_MIRROR|g; s|http://security.ubuntu.com/ubuntu/|$APT_MIRROR|g" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
      libreoffice-impress libreoffice-core fonts-noto-cjk fonts-noto-cjk-extra \
      fonts-noto-color-emoji fonts-liberation2 fonts-crosextra-carlito \
      fonts-crosextra-caladea fontconfig ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
# OFL fonts, fixed upstream release tags. No browser download is needed.
ARG SOURCE_HAN_SANS_BASE=https://raw.githubusercontent.com/adobe-fonts/source-han-sans/2.004R/SubsetOTF/CN
ARG SOURCE_HAN_SERIF_BASE=https://raw.githubusercontent.com/adobe-fonts/source-han-serif/2.003R/SubsetOTF/CN
RUN mkdir -p /usr/share/fonts/opentype/source-han \
    && for weight in ExtraLight Light Normal Regular Medium Bold Heavy; do \
      curl --fail --location --retry 3 "$SOURCE_HAN_SANS_BASE/SourceHanSansCN-$weight.otf" \
        -o "/usr/share/fonts/opentype/source-han/SourceHanSansCN-$weight.otf"; \
    done \
    && for weight in ExtraLight Light Regular Medium SemiBold Bold Heavy; do       curl --fail --location --retry 3 "$SOURCE_HAN_SERIF_BASE/SourceHanSerifCN-$weight.otf"         -o "/usr/share/fonts/opentype/source-han/SourceHanSerifCN-$weight.otf"; \
    done
COPY fontconfig/99-courseware-alias.conf /etc/fonts/conf.d/
RUN fc-cache -f
WORKDIR /app
COPY requirements.txt /app/render_service/requirements.txt
RUN if [ -n "$PIP_INDEX_URL" ]; then \
      python -m pip install --no-cache-dir --index-url "$PIP_INDEX_URL" -r /app/render_service/requirements.txt; \
    else python -m pip install --no-cache-dir -r /app/render_service/requirements.txt; fi
COPY . /app/render_service/
RUN chown -R pwuser:pwuser /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER pwuser
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=12)"
CMD ["python", "-m", "uvicorn", "render_service.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
