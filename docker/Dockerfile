# pdfua: CPU only. The model runs wherever your endpoint is; this image only reads and writes PDFs.
FROM python:3.12-slim

ARG VERAPDF=1
ARG VERAPDF_VERSION=1.30.4
ARG VERAPDF_SHA256=04415ef3f149526a3048b9889723e81320ddf013bd891bcc7f0f297f3eadcc23
RUN apt-get update && apt-get install -y --no-install-recommends fonts-liberation \
    && if [ "$VERAPDF" = "1" ]; then \
         apt-get install -y --no-install-recommends default-jre-headless curl unzip \
         && curl -fsSL -o /tmp/vera.zip "https://software.verapdf.org/releases/${VERAPDF_VERSION%.*}/verapdf-greenfield-${VERAPDF_VERSION}-installer.zip" \
         && echo "$VERAPDF_SHA256  /tmp/vera.zip" | sha256sum -c - \
         && unzip -q /tmp/vera.zip -d /tmp/vera \
         && printf '%s\n' '<?xml version="1.0" encoding="UTF-8" standalone="no"?>' \
              '<AutomatedInstallation langpack="eng">' \
              '<com.izforge.izpack.panels.htmlhello.HTMLHelloPanel id="welcome"/>' \
              '<com.izforge.izpack.panels.target.TargetPanel id="install_dir"><installpath>/opt/verapdf</installpath></com.izforge.izpack.panels.target.TargetPanel>' \
              '<com.izforge.izpack.panels.packs.PacksPanel id="sdk_pack_select"><pack index="0" name="veraPDF GUI" selected="false"/><pack index="1" name="veraPDF Batch files" selected="true"/><pack index="2" name="veraPDF Validation model" selected="true"/><pack index="3" name="veraPDF Documentation" selected="false"/><pack index="4" name="veraPDF Sample Plugins" selected="false"/></com.izforge.izpack.panels.packs.PacksPanel>' \
              '<com.izforge.izpack.panels.install.InstallPanel id="install"/>' \
              '<com.izforge.izpack.panels.finish.FinishPanel id="finish"/>' \
              '</AutomatedInstallation>' > /tmp/auto.xml \
         && sh /tmp/vera/verapdf-*/verapdf-install /tmp/auto.xml \
         && ln -s /opt/verapdf/verapdf /usr/local/bin/verapdf \
         && apt-get purge -y curl unzip && rm -rf /tmp/vera /tmp/vera.zip /tmp/auto.xml; \
       fi \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

# Fonts for embedding: host font folders are mounted under /fonts (see docker-compose.yml).
ENV PDFUA_FONT_DIRS=/fonts:/usr/share/fonts
# The work log; compose mounts ./log here so it outlives the container.
ENV PDFUA_LOG_DIR=/log
WORKDIR /work
ENTRYPOINT ["pdfua"]
CMD ["--help"]
