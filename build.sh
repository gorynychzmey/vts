#!/usr/bin/env bash
set -euo pipefail

ENGINE="${CONTAINER_ENGINE:-podman}"
IMAGE_REPO="${IMAGE_REPO:-ghcr.io/OWNER/vts}"
APT_MIRROR="${APT_MIRROR:-http://deb.debian.org/debian}"
APT_SECURITY_MIRROR="${APT_SECURITY_MIRROR:-http://deb.debian.org/debian-security}"
USE_BUILDX="${USE_BUILDX:-auto}"
BUILDX_CACHE_REPO="${BUILDX_CACHE_REPO:-${IMAGE_REPO}}"
BUILDX_CACHE_MODE="${BUILDX_CACHE_MODE:-max}"
BUILDX_PLATFORM="${BUILDX_PLATFORM:-}"
BUILDX_PROGRESS="${BUILDX_PROGRESS:-auto}"
VERSION_OVERRIDE="${VERSION_OVERRIDE:-}"
# false: build and test only. Nothing is written to a registry, the build cache
# included, and the local `latest` tag stays where it is.
PUSH_IMAGES="${PUSH_IMAGES:-true}"
case "${PUSH_IMAGES}" in
  true|false) ;;
  *)
    echo "Invalid PUSH_IMAGES value: ${PUSH_IMAGES} (expected: true|false)"
    exit 1
    ;;
esac
if [[ -n "${VERSION_OVERRIDE}" ]]; then
  VERSION="${VERSION_OVERRIDE}"
else
  VERSION="$(python scripts/get_version.py)"
fi

if ! [[ "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Invalid version '${VERSION}'. Expected semver: X.Y.Z"
  exit 1
fi

VTS_IMAGE="${IMAGE_REPO}:${VERSION}"
VTS_LATEST="${IMAGE_REPO}:latest"
image_tags=(-t "${VTS_IMAGE}")
if [[ "${PUSH_IMAGES}" == "true" ]]; then
  image_tags+=(-t "${VTS_LATEST}")
fi

push_images() {
  local engine="${1}"
  if [[ "${PUSH_IMAGES}" != "true" ]]; then
    echo "PUSH_IMAGES=false: ${VTS_IMAGE} was built and tested, nothing is pushed"
    return
  fi
  echo "Pushing images"
  "${engine}" push "${VTS_IMAGE}"
  "${engine}" push "${VTS_LATEST}"
}

run_tests_in_container() {
  local runtime="${1}"
  local tests_dir="${PWD}/tests"
  local pg_container="vts-test-pg"
  local pg_network="vts-test-net"
  local -a run_args
  run_args=(run --rm --entrypoint sh)
  if [[ -d "${tests_dir}" ]]; then
    run_args+=(-v "${tests_dir}:/app/tests:ro")
  else
    echo "Tests directory not found at ${tests_dir}"
    exit 1
  fi

  # DB-integration tests require a real Postgres (no sqlite fallback, VOS-63).
  # Bring up a throwaway Postgres on a dedicated network so the test
  # container can reach it by name, then tear both down no matter how
  # pytest exits. set -euo pipefail makes a failed pytest abort the script,
  # so cleanup is wired through a trap to avoid leaking the container/network.
  _CLEANUP_RUNTIME="${runtime}"
  _CLEANUP_PG_CONTAINER="${pg_container}"
  _CLEANUP_PG_NETWORK="${pg_network}"
  cleanup_test_pg() {
    "${_CLEANUP_RUNTIME}" rm -f "${_CLEANUP_PG_CONTAINER}" >/dev/null 2>&1 || true
    "${_CLEANUP_RUNTIME}" network rm "${_CLEANUP_PG_NETWORK}" >/dev/null 2>&1 || true
  }
  trap cleanup_test_pg EXIT

  echo "Creating test network ${pg_network}"
  "${runtime}" network create "${pg_network}" >/dev/null 2>&1 || true

  echo "Starting Postgres container ${pg_container}"
  # pgvector image, matching docker-compose.yml and .github/workflows/tests.yml.
  # Plain postgres:16 lacks the `vector` extension, so the speaker-registry tests (Vector columns, CREATE EXTENSION vector) fail here
  # while passing everywhere else — the exact dev/CI/prod split this must avoid.
  "${runtime}" run -d --rm --name "${pg_container}" --network "${pg_network}" \
    -e POSTGRES_USER=vts -e POSTGRES_PASSWORD=vts -e POSTGRES_DB=vts_test \
    pgvector/pgvector:pg17 >/dev/null

  # Wait for the DATABASE, not just the server. `pg_isready` answers "ready"
  # while the entrypoint is still running initdb: the official image starts a
  # temporary server on a local socket during that pass, before POSTGRES_DB has
  # been created. build-1.7.82 failed exactly there — `pg_isready` passed and
  # the very next psql died with `database "vts_test" does not exist`, 1.1s
  # apart. Polling with the same query the next step runs closes that window.
  echo "Waiting for Postgres to become ready"
  local ready=false
  local i
  for i in $(seq 1 60); do
    if "${runtime}" exec "${pg_container}" \
        psql -U vts -d vts_test -tAc 'select 1' >/dev/null 2>&1; then
      ready=true
      break
    fi
    sleep 1
  done
  if [[ "${ready}" != "true" ]]; then
    echo "Postgres did not become ready in time"
    "${runtime}" logs "${pg_container}" 2>&1 | tail -20
    exit 1
  fi

  # Create the vector extension — the image only SHIPS pgvector, it does not
  # enable it. tests.yml does this explicitly and docker-compose does it from
  # scripts/pg-init-app-role.sh at init; build.sh did neither, so it was the one
  # environment where the extension was missing. Tests build their schema with
  # create_all, which includes voice_samples' VECTOR column, so every DB test
  # here died on `type "vector" does not exist` while the same tests passed in
  # CI and locally — exactly the dev/CI split the comment above warns against.
  # Caught when build-1.5.38 failed with the suite green everywhere else.
  echo "Creating the vector extension in ${pg_container}"
  "${runtime}" exec "${pg_container}" \
    psql -U vts -d vts_test -v ON_ERROR_STOP=1 \
    -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null

  run_args+=(--network "${pg_network}")
  run_args+=(-e "VTS_TEST_DATABASE_URL=postgresql+asyncpg://vts:vts@${pg_container}:5432/vts_test")

  echo "Running tests inside container ${VTS_IMAGE}"
  # Test dependencies install + presence assert before pytest runs (vts-gxw):
  # async tests silently report 'passed' if pytest-asyncio is missing
  # despite @pytest.mark.asyncio, so guard explicitly. Eight consecutive
  # CI failures on 2026-05-22 traced to this gap.
  # The --no-index line comes first and fails if the image lacks a runtime
  # library: requirements-dev.txt would fetch it and hide that.
  "${runtime}" "${run_args[@]}" "${VTS_IMAGE}" -lc \
    "pip install -q --no-index -r requirements.txt \
     && pip install -q -r requirements-dev.txt \
     && python -c 'import pytest_asyncio; print(\"pytest-asyncio\", pytest_asyncio.__version__)' \
     && python -m pytest -q tests"
}

echo "Building version ${VERSION}"
echo "APT_MIRROR=${APT_MIRROR}"
echo "APT_SECURITY_MIRROR=${APT_SECURITY_MIRROR}"

if [[ -f /proc/version ]] && grep -qi "microsoft" /proc/version; then
  case "$(pwd)" in
    /mnt/*)
      echo "WARNING: WSL build from /mnt/* is slower. Prefer repo under /home/<user>/..."
      ;;
  esac
fi

use_buildx=false
if [[ "${ENGINE}" == "docker" ]]; then
  if docker buildx version >/dev/null 2>&1; then
    case "${USE_BUILDX}" in
      auto|true)
        use_buildx=true
        ;;
      false)
        use_buildx=false
        ;;
      *)
        echo "Invalid USE_BUILDX value: ${USE_BUILDX} (expected: auto|true|false)"
        exit 1
        ;;
    esac
  elif [[ "${USE_BUILDX}" == "true" ]]; then
    echo "USE_BUILDX=true but docker buildx is not available"
    exit 1
  fi
fi

if [[ "${use_buildx}" == "true" ]]; then
  echo "Build mode: docker buildx + registry cache"
  echo "BUILDX_CACHE_REPO=${BUILDX_CACHE_REPO}"
  echo "BUILDX_CACHE_MODE=${BUILDX_CACHE_MODE}"
  if [[ "${BUILDX_PLATFORM}" == *,* ]]; then
    echo "BUILDX_PLATFORM=${BUILDX_PLATFORM} is multi-platform."
    echo "Tests before push require loading image locally; use a single platform."
    exit 1
  fi
  common_args=(
    --build-arg "VTS_VERSION=${VERSION}"
    --build-arg "APT_MIRROR=${APT_MIRROR}"
    --build-arg "APT_SECURITY_MIRROR=${APT_SECURITY_MIRROR}"
    --progress "${BUILDX_PROGRESS}"
  )
  if [[ -n "${BUILDX_PLATFORM}" ]]; then
    common_args+=(--platform "${BUILDX_PLATFORM}")
  fi

  cache_args=(--cache-from "type=registry,ref=${BUILDX_CACHE_REPO}:buildcache-vts")
  if [[ "${PUSH_IMAGES}" == "true" ]]; then
    cache_args+=(--cache-to "type=registry,ref=${BUILDX_CACHE_REPO}:buildcache-vts,mode=${BUILDX_CACHE_MODE}")
  fi

  docker buildx build \
    -f docker/vts.Dockerfile \
    "${common_args[@]}" \
    "${cache_args[@]}" \
    "${image_tags[@]}" \
    --load .

  run_tests_in_container "docker"
  push_images "docker"
else
  echo "Build mode: classic ${ENGINE} build"
  "${ENGINE}" build \
    -f docker/vts.Dockerfile \
    --build-arg VTS_VERSION="${VERSION}" \
    --build-arg APT_MIRROR="${APT_MIRROR}" \
    --build-arg APT_SECURITY_MIRROR="${APT_SECURITY_MIRROR}" \
    "${image_tags[@]}" .

  run_tests_in_container "${ENGINE}"
  push_images "${ENGINE}"
fi

echo "Done"
