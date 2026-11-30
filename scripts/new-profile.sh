#!/usr/bin/env sh
# Scrava profile bootstrap: creates a ready-to-run deployment project with a
# starter profile, WITHOUT cloning the Scrava Core repository.
#
#   curl -fsSL https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.sh | sh -s -- my_client
#
# Options (after "--"):
#   <name>            project directory and profile package (underscores, no hyphens)
#   --ref <tag>       Scrava Core tag/branch to pin (default: $SCRAVA_REF or v0.16.2)
#   --install         create .venv and install the dependencies
#   --force           allow writing into a non-empty directory
#
# Environment:
#   SCRAVA_REF        same as --ref
#   SCRAVA_RAW_BASE   override the download base URL (testing; file:// works)
set -eu

REPO="dantejvar28/Scrava"
DEFAULT_REF="v0.16.2"
REF="${SCRAVA_REF:-$DEFAULT_REF}"
NAME=""
INSTALL=0
FORCE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --ref) REF="${2:?--ref needs a value}"; shift 2 ;;
    --install) INSTALL=1; shift ;;
    --force) FORCE=1; shift ;;
    -h|--help) sed -n '2,16p' "$0" 2>/dev/null || true; exit 0 ;;
    -*) echo "Unknown option: $1" >&2; exit 2 ;;
    *) NAME="$1"; shift ;;
  esac
done

if [ -z "$NAME" ]; then
  printf "Profile name (e.g. acme_profile): "
  read -r NAME < /dev/tty
fi
case "$NAME" in
  ""|[0-9]*|*[!a-z0-9_]*)
    echo "Invalid name '$NAME': use lowercase letters, digits and underscores, not starting with a digit." >&2
    exit 2 ;;
esac

BASE="${SCRAVA_RAW_BASE:-https://raw.githubusercontent.com/$REPO/$REF}"
DEST="$NAME"
PKG="$NAME"
TITLE="$(printf '%s' "$NAME" | tr '_' ' ')"

if [ -e "$DEST" ] && [ -n "$(ls -A "$DEST" 2>/dev/null)" ] && [ "$FORCE" -ne 1 ]; then
  echo "Directory '$DEST' already exists and is not empty (use --force)." >&2
  exit 1
fi

fetch() { # <remote path> <local path>
  mkdir -p "$(dirname "$2")"
  url="$BASE/$(printf '%s' "$1" | sed 's/ /%20/g')"
  curl -fsSL "$url" -o "$2" || { echo "Download failed: $url" >&2; exit 1; }
}

echo "Creating '$DEST' (Scrava Core $REF)..."
mkdir -p "$DEST"
cd "$DEST"

# --- Files taken from Scrava Core at the pinned ref -------------------------
fetch main.py main.py
fetch config/scrava.toml.example config/scrava.toml
fetch examples/streamlit/config.toml.example .streamlit/config.toml
for f in "User Local" UserSources NetsuiteIntermediateDB NetSuiteCredentials NetsuiteLink MailLogin; do
  fetch "examples/env/$f.env.example" "LoginDB/$f.env.example"
done

# Point the config at the new profile and the pinned core ref.
sed -e "s|^profile_package = .*|profile_package = \"$PKG\"|" \
    -e "s|^name = \"Scrava\"|name = \"$TITLE\"|" \
    -e "s|^default_ref = .*|default_ref = \"$REF\"|" \
    config/scrava.toml > config/scrava.toml.tmp && mv config/scrava.toml.tmp config/scrava.toml

# --- Profile package ---------------------------------------------------------
mkdir -p "$PKG/pages" "$PKG/modules" "$PKG/operations" "$PKG/queries" "$PKG/assets" \
         tests/profile Data
touch "$PKG/queries/.gitkeep" "$PKG/assets/.gitkeep"

cat > "$PKG/__init__.py" <<EOF
from .profile import PROFILE

__all__ = ["PROFILE"]
EOF

cat > "$PKG/profile.py" <<EOF
"""Manifest for the $NAME profile."""

from scrava_core.api import ProfileManifest

PROFILE = ProfileManifest(
    id="$NAME",
    name="$TITLE",
    core_version=">=0.14,<1.0",
    page_packages=("$PKG.pages",),
    operation_packages=("$PKG.operations",),
    home_page="profile.home",
    enabled_integrations=(),
    module_packages=("$PKG.modules",),
    query_directory="queries",
    assets_directory="assets",
)
EOF

for d in pages modules operations; do
  printf '' > "$PKG/$d/__init__.py"
done

cat > "$PKG/pages/home.py" <<EOF
"""Landing page for the $NAME profile."""

import streamlit as st

PAGE_CONFIG = {
    "id": "profile.home",
    "title": "Inicio",
    "visible": 1,
    "MinRolAccess": 0,
    "priority": 1,
}


def Show() -> None:
    st.title("$TITLE")
    st.write("Perfil creado con scripts/new-profile.sh. Agrega paginas en pages/.")
EOF

cat > tests/profile/test_smoke.py <<EOF
"""Smoke tests: the manifest loads and the home page is importable."""

import importlib

from $PKG import PROFILE


def test_manifest():
    assert PROFILE.id == "$NAME"
    assert PROFILE.home_page == "profile.home"


def test_home_page_config():
    page = importlib.import_module("$PKG.pages.home")
    assert page.PAGE_CONFIG["id"] == "profile.home"
    assert callable(page.Show)
EOF

# --- Project files -----------------------------------------------------------
cat > pyproject.toml <<EOF
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "scrava-profile-$(printf '%s' "$NAME" | tr '_' '-')"
version = "0.1.0"
requires-python = ">=3.13"
dependencies = [
    "scrava-core @ git+https://github.com/$REPO@$REF",
]

[project.optional-dependencies]
dev = ["pytest>=9.0"]

[tool.setuptools.packages.find]
include = ["$PKG*"]

[tool.pytest.ini_options]
testpaths = ["tests/profile"]
pythonpath = ["."]
EOF

cat > .gitignore <<'EOF'
LoginDB/
*.env
Data/
.venv/
__pycache__/
*.egg-info/
.pytest_cache/
EOF
# Keep the *.env.example templates tracked.
printf '!LoginDB/*.env.example\n' >> .gitignore

cat > README.md <<EOF
# $TITLE

Scrava deployment generated by \`scripts/new-profile.sh\` (core $REF).

## Setup

\`\`\`bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\\Scripts\\Activate.ps1
pip install -e ".[dev]"
cp "LoginDB/User Local.env.example" "LoginDB/User Local.env"   # edit with real values
streamlit run main.py
pytest tests/profile -q
\`\`\`

Edit \`config/scrava.toml\` for your deployment. Real credentials live in
\`LoginDB/*.env\` and are never committed. The profile code is in \`$PKG/\` and
must import only \`scrava_core.api\`.
EOF

if [ "$INSTALL" -eq 1 ]; then
  echo "Installing dependencies..."
  python -m venv .venv
  if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=.venv/Scripts/python; fi
  "$PY" -m pip install -q -e ".[dev]"
fi

cat <<EOF

Done. Next steps:
  cd $DEST
  python -m venv .venv && . .venv/bin/activate
  pip install -e ".[dev]"
  cp "LoginDB/User Local.env.example" "LoginDB/User Local.env"
  streamlit run main.py
EOF
