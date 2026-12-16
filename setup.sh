#!/usr/bin/env bash
# Owned by the project template (cs-project-template): change it there.
# Creates .venv, installs the project with its dev tools, installs the pre-commit hooks.
set -euo pipefail

if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
  echo "Do not source this script. Run: ./setup.sh"
  return 1
fi

usage() {
  cat <<USAGE
Usage: ./setup.sh [--python=<interpreter>] [--pip]

  --python=<interpreter>        Python used to create .venv (default: python3 when it is 3.11 or newer, otherwise
                                  the newest of python3.14 ... python3.11 found)
  --pip                         install with pip instead of uv: slower, and every project has its own copy of the packages
USAGE
}

PYTHON=""
INSTALLER="uv"
for arg in "$@"; do
  case "${arg}" in
    --python=*) PYTHON="${arg#*=}" ;;
    --pip) INSTALLER="pip" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: ${arg}"; usage; exit 1 ;;
  esac
done

recent_enough() { command -v "$1" >/dev/null 2>&1 && "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; }
if [[ -z "${PYTHON}" ]]; then
  for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
    if recent_enough "${candidate}"; then PYTHON="${candidate}"; break; fi
  done
  PYTHON="${PYTHON:-python3}"
fi

echo "Using Python: ${PYTHON} ($("${PYTHON}" --version 2>&1))"

if ! "${PYTHON}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Error: Python 3.11 or newer is required."
  echo "Found:"
  "${PYTHON}" --version
  exit 1
fi

if [[ "${INSTALLER}" == "uv" ]] && ! command -v uv >/dev/null 2>&1; then
  cat >&2 <<'MISSING'
Error: uv is not installed (or not on the PATH). Nothing was done.

This script installs the Python packages with uv, https://docs.astral.sh/uv/:
  - it keeps each package once on the disk, shared by all the projects; pip copies them all into each one (hundreds of MB)
  - it is much faster, from the second project on in seconds

Install it, once for all the projects, in one of these ways, then run this script again in a new terminal:
  curl -LsSf https://astral.sh/uv/install.sh | sh   preferred: uv's own installer, the latest version on any system, in
                                                    ~/.local/bin: no sudo, no Python; `uv self update` updates it
  brew install uv                                   as good, where Homebrew is used already (macOS)
  pipx install uv                                   as good, where pipx is used already
Not apt: Ubuntu up to 26.04 does not have it. Not pip: newer systems refuse it outside a venv, and it ties uv to one Python.

Or go on without it, with pip:
  ./setup.sh --pip
MISSING
  exit 1
fi

"${PYTHON}" -m venv .venv

# shellcheck disable=SC1091
source .venv/bin/activate

# the same .venv with either
install_packages() {
  if [[ "${INSTALLER}" == "uv" ]]; then uv pip install --python .venv "$@"; else python -m pip install "$@"; fi
}
echo "Installing with ${INSTALLER}"

install_packages --upgrade pip setuptools wheel
install_packages -e ".[dev]"

pre-commit install

echo "Setup complete."
echo ""
echo "Next:"
echo "  source .venv/bin/activate"
echo "  ./open-code.sh   # VS Code with the venv"
