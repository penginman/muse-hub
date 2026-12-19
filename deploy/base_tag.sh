#!/bin/sh
# Print the content-hash tag for the base image.
#
# The base image (deploy/Dockerfile.base) is tagged by the hash of its only
# inputs, so the tag changes exactly when the base content would: unchanged
# inputs keep the published base (and its digest) reusable, changed inputs
# get a fresh tag instead of silently reusing stale dependencies.
# Run from the repository root. amd64 uses the bare tag; other arches append
# a suffix (e.g. "<tag>-arm64").
set -eu
cat deploy/Dockerfile.base backend/requirements.txt | sha256sum | cut -c1-12
