ARG PYTHON_VERSION=3.12

# Dashboard is built from source here, so the panel UI always matches the backend of this source tree.
# (vite only: type errors do not block the build; `npm run build` in app/dashboard still runs tsc.)
FROM node:20-slim AS dashboard
WORKDIR /dash
COPY app/dashboard/ ./
ENV NODE_OPTIONS=--max-old-space-size=1536
# Building the panel UI takes ~1.5 GB of memory, which brings a small VPS (and the panel running on it) to a halt. A release ships it
# ready-made; it is used only when its stamp matches the sources in this tree, otherwise it is built here.
RUN set -e; if [ -f build/index.html ] && [ "$(cat build/.source 2>/dev/null)" = "$(node fingerprint.cjs)" ]; then \
      echo "using the ready-made panel UI"; cp -r build /out; rm -f /out/.source; \
    else \
      npm ci --no-audit --no-fund --ignore-scripts || npm install --no-audit --no-fund --ignore-scripts; \
      npx chakra-cli tokens ./chakra.config.ts || true; \
      cp public/statics/locales/en.json src/locales/en.json; \
      VITE_BASE_API=/api/ npx vite build --outDir /out --assetsDir statics; \
    fi; cp /out/index.html /out/404.html

FROM python:$PYTHON_VERSION-slim AS build

ENV PYTHONUNBUFFERED=1
# glibc creates one malloc arena per thread; with the scheduler/threadpool this fragments and RSS keeps growing
ENV MALLOC_ARENA_MAX=2
# Go programs inside the container (Xray, Hysteria): soft memory ceiling -> the collector works harder near it instead of letting RSS drift up
ENV GOMEMLIMIT=384MiB

WORKDIR /code

COPY scripts/fetch_core.py /tmp/fetch_core.py

# Xray core: pinned + checksum-verified, so two builds of the same source always give the same core
ARG XRAY_VERSION=26.12.22
ARG XRAY_SHA256_AMD64=70d9c5eaee8950b117c1a00ee118ae1e65d3bfd4217c7447a4b37b0cb9d7d34e
ARG XRAY_SHA256_ARM64=8285bb6947cd549abdee391ec022860bdf1230a410b4fc57bd2ecbedbe9c4bd6
RUN set -eu; \
    case "$(uname -m)" in \
      x86_64)  X_ARCH=64; X_SHA="$XRAY_SHA256_AMD64" ;; \
      aarch64) X_ARCH=arm64-v8a; X_SHA="$XRAY_SHA256_ARM64" ;; \
      *) echo "unsupported architecture for xray: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    python3 /tmp/fetch_core.py "https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION}/Xray-linux-${X_ARCH}.zip" "$X_SHA" \
      --zip xray=/usr/local/bin/xray geoip.dat=/usr/local/share/xray/geoip.dat geosite.dat=/usr/local/share/xray/geosite.dat

# Hysteria 2 server (separate process managed by Marzban, not an Xray inbound). Pinned + checksum-verified.
ARG HYSTERIA_VERSION=2.13.0
ARG HYSTERIA_SHA256_AMD64=907ba8c9693edb104b20582681fb7dc15639d5b64a9cbb616a7b539190a86691
ARG HYSTERIA_SHA256_ARM64=a68a61a84452ca250ce0368202521965ca9cc9d801a404f1dc9008ac6cf677a7
RUN set -eu; \
    case "$(uname -m)" in \
      x86_64)  H_ARCH=amd64; H_SHA="$HYSTERIA_SHA256_AMD64" ;; \
      aarch64) H_ARCH=arm64; H_SHA="$HYSTERIA_SHA256_ARM64" ;; \
      *) echo "unsupported architecture for hysteria: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    python3 /tmp/fetch_core.py "https://github.com/apernet/hysteria/releases/download/app%2Fv${HYSTERIA_VERSION}/hysteria-linux-${H_ARCH}" "$H_SHA" \
      --file /usr/local/bin/hysteria

COPY ./requirements.txt /code/
RUN python3 -m pip install --upgrade pip "setuptools<81" \
    && pip install --no-cache-dir --upgrade -r /code/requirements.txt \
    # the Drive bot only talks to Drive v3; the other ~500 bundled Google API descriptions are dead weight
    && find "$(python3 -c 'import googleapiclient,os;print(os.path.dirname(googleapiclient.__file__))')/discovery_cache/documents" \
         -name '*.json' ! -name 'drive.v3.json' -delete \
    && pip uninstall -y -q pip

# only what runs: the dashboard sources, tests and docs stay out of the image
FROM python:$PYTHON_VERSION-slim AS tree
COPY . /code
RUN cd /code && find app/dashboard -mindepth 1 -maxdepth 1 ! -name '*.py' -exec rm -rf {} + \
    && rm -rf tests integrations/gdrive-bot/tests docs .github *.md && python3 -m compileall -q -j0 . || true

FROM python:$PYTHON_VERSION-slim

ENV PYTHON_LIB_PATH=/usr/local/lib/python${PYTHON_VERSION%.*}/site-packages
WORKDIR /code

RUN rm -rf $PYTHON_LIB_PATH/*

COPY --from=build $PYTHON_LIB_PATH $PYTHON_LIB_PATH
COPY --from=build /usr/local/bin /usr/local/bin
COPY --from=build /usr/local/share/xray /usr/local/share/xray

COPY --from=tree /code /code
COPY --from=dashboard /out /code/app/dashboard/build

RUN ln -s /code/marzban-cli.py /usr/bin/marzban-cli \
    && chmod +x /usr/bin/marzban-cli \
    && marzban-cli completion install --shell bash

CMD ["bash", "-c", "alembic upgrade head && exec python main.py"]
