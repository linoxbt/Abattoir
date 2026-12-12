#!/bin/sh
# Regenerate requirements.lock: every package the image installs, pinned with hashes, for Linux x86-64 and
# Python 3.12 (the image's platform). Run from the repository root after changing requirements.txt.
set -e
uv pip compile requirements.txt --generate-hashes --python-version 3.12 \
    --python-platform x86_64-manylinux_2_28 --no-header --output-file requirements.lock
