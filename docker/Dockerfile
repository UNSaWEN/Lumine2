ARG CUDA_BASE=nvcr.io/nvidia/cuda:13.0.2-devel-ubuntu24.04
ARG RUNTIME_IMAGE=nvcr.io/nvidia/cuda:13.0.2-devel-ubuntu24.04

# Pass --build-context upstream=<checked-out Lumine2/server directory>.
# The placeholder makes a missing context fail locally instead of pulling an image.
FROM scratch AS upstream
COPY Dockerfile /placeholder

# A named build context may replace this stage with a local wheel directory.
FROM scratch AS wheelhouse
COPY Dockerfile /placeholder

# Reuse an already validated CUDA/Python runtime when only SASH source changed.
# This target is opt-in; dependency pins are checked before installing the source.
FROM ${RUNTIME_IMAGE} AS reuse
WORKDIR /opt/sash
RUN rm -rf /opt/sash/sash
COPY --from=upstream /pyproject.toml /README.md /LICENSE /start.sh ./
COPY --from=upstream /sash ./sash
COPY guard/ /opt/lumine2/guard/
RUN python /opt/lumine2/guard/make_start.py start.sh guarded_start.sh
RUN python - <<'PY'
import importlib.metadata
import tomllib

from packaging.requirements import Requirement

with open("pyproject.toml", "rb") as file:
    dependencies = tomllib.load(file)["project"]["dependencies"]
for dependency in dependencies:
    requirement = Requirement(dependency)
    if requirement.name in {"flash-attn", "causal-conv1d"}:
        continue  # SASH's portable Triton backends replace these extensions.
    if requirement.marker is not None and not requirement.marker.evaluate():
        continue
    installed = importlib.metadata.version(requirement.name)
    if installed not in requirement.specifier:
        raise SystemExit(f"Runtime has {requirement.name}=={installed}; expected {requirement}")
PY
RUN python -m pip install --no-index --no-deps --no-build-isolation -e . \
    && python -m sash.check_install --imports-only
ENV HF_HOME=/cache/huggingface \
    XDG_CACHE_HOME=/cache/xdg \
    TORCH_EXTENSIONS_DIR=/cache/torch-extensions \
    TRITON_CACHE_DIR=/cache/triton \
    CUDA_CACHE_PATH=/cache/cuda \
    TMPDIR=/cache/tmp
ENTRYPOINT ["bash", "guarded_start.sh"]
CMD ["--idle-reset-secs", "3600", "--log-file", "/dev/null"]

FROM ${CUDA_BASE} AS final

ARG OFFLINE_WHEELS=0

ENV DEBIAN_FRONTEND=noninteractive \
    CUDA_HOME=/usr/local/cuda \
    UV_PYTHON_INSTALL_DIR=/opt/lumine2-python \
    VIRTUAL_ENV=/opt/venv \
    PYTHON_BIN=/opt/venv/bin/python \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/local/cuda/bin:${PATH} \
    ATTENTION_BACKEND=portable \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN if ! command -v c++ >/dev/null || ! command -v curl >/dev/null \
        || ! test -f /etc/ssl/certs/ca-certificates.crt; then \
        apt-get update \
        && apt-get install -y --no-install-recommends ca-certificates curl build-essential \
        && rm -rf /var/lib/apt/lists/*; \
    fi \
    && if ! command -v uv >/dev/null; then \
        curl --fail --location --silent --show-error https://astral.sh/uv/install.sh -o /tmp/install-uv.sh \
        && UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh /tmp/install-uv.sh \
        && rm /tmp/install-uv.sh; \
    fi \
    && uv venv --python 3.13 --managed-python "$VIRTUAL_ENV" \
    && python -m ensurepip

WORKDIR /opt/lumine2/server
COPY --from=upstream /pyproject.toml /README.md /LICENSE /start.sh ./
COPY --from=upstream /sash ./sash
COPY guard/ /opt/lumine2/guard/
RUN python /opt/lumine2/guard/make_start.py start.sh guarded_start.sh

# Use the project's pinned dependencies and its portable Triton backends.
# The Linux flash-attn and causal-conv1d extensions need lengthy GPU-specific builds.
RUN --mount=type=bind,from=wheelhouse,target=/wheelhouse,readonly \
    if [ "$OFFLINE_WHEELS" = 1 ]; then \
        export PIP_NO_INDEX=1 PIP_FIND_LINKS=/wheelhouse; \
    fi \
    && if [ "$OFFLINE_WHEELS" = 1 ]; then \
        python -m pip install --no-cache-dir 'setuptools>=77,<82' wheel packaging; \
    else \
        python -m pip install --no-cache-dir --upgrade pip 'setuptools>=77,<82' wheel packaging; \
    fi \
    && if [ "$OFFLINE_WHEELS" = 1 ]; then \
        python -m pip install --no-cache-dir torch==2.12.0+cu130 torchvision==0.27.0+cu130; \
    else \
        python -m pip install --no-cache-dir torch==2.12.0+cu130 torchvision==0.27.0+cu130 \
            --extra-index-url https://download.pytorch.org/whl/cu130; \
    fi

RUN python - <<'PY' > /tmp/sash-requirements.txt
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
excluded = {"torch", "torchvision", "flash-attn", "causal-conv1d"}
for dependency in project["project"]["dependencies"]:
    requirement = Requirement(dependency)
    if requirement.name not in excluded and (
        requirement.marker is None or requirement.marker.evaluate()
    ):
        print(dependency)
PY

RUN --mount=type=bind,from=wheelhouse,target=/wheelhouse,readonly \
    if [ "$OFFLINE_WHEELS" = 1 ]; then \
        export PIP_NO_INDEX=1 PIP_FIND_LINKS=/wheelhouse; \
    fi \
    && python -m pip install --no-cache-dir -r /tmp/sash-requirements.txt ninja \
    && python -m pip install --no-cache-dir --no-build-isolation --no-deps -e . \
    && python -m sash.check_install --imports-only \
    && rm /tmp/sash-requirements.txt

ENV HF_HOME=/cache/huggingface \
    XDG_CACHE_HOME=/cache/xdg \
    TORCH_EXTENSIONS_DIR=/cache/torch-extensions \
    TRITON_CACHE_DIR=/cache/triton \
    CUDA_CACHE_PATH=/cache/cuda \
    TMPDIR=/cache/tmp

EXPOSE 8000
ENTRYPOINT ["bash", "guarded_start.sh"]
CMD ["--idle-reset-secs", "3600", "--log-file", "/dev/null"]
