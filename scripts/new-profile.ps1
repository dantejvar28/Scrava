# Scrava profile bootstrap (PowerShell): creates a ready-to-run deployment
# project with a starter profile, WITHOUT cloning the Scrava Core repository.
#
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.ps1))) my_client
#   (extra options: -Ref v0.17.1 -Install -Force)
#
# Environment: SCRAVA_REF (same as -Ref), SCRAVA_RAW_BASE (override download base).
[CmdletBinding()]
param(
    [string]$Name,
    [string]$Ref,
    [switch]$Install,
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$Start = (Get-Location).Path
trap { Set-Location -LiteralPath $Start; throw }

$Repo = 'dantejvar28/Scrava'
$DefaultRef = 'v0.17.1'
if (-not $Ref) { $Ref = if ($env:SCRAVA_REF) { $env:SCRAVA_REF } else { $DefaultRef } }
if (-not $Name) { $Name = Read-Host 'Profile name (e.g. acme_profile)' }
if ($Name -notmatch '^[a-z_][a-z0-9_]*$') {
    throw "Invalid name '$Name': use lowercase letters, digits and underscores, not starting with a digit."
}
$Base = if ($env:SCRAVA_RAW_BASE) { $env:SCRAVA_RAW_BASE } else { "https://raw.githubusercontent.com/$Repo/$Ref" }
$Title = $Name -replace '_', ' '
$Pkg = $Name

if ((Test-Path $Name) -and (Get-ChildItem $Name -Force | Select-Object -First 1) -and -not $Force) {
    throw "Directory '$Name' already exists and is not empty (use -Force)."
}

$Utf8 = New-Object System.Text.UTF8Encoding($false)
function Write-Text([string]$Path, [string]$Text) {
    $dir = Split-Path -Parent $Path
    if ($dir) { New-Item -ItemType Directory -Force $dir | Out-Null }
    [System.IO.File]::WriteAllText((Join-Path (Get-Location) $Path), ($Text -replace "`r`n", "`n"), $Utf8)
}
function Get-Remote([string]$Remote, [string]$Local) {
    $dir = Split-Path -Parent $Local
    if ($dir) { New-Item -ItemType Directory -Force $dir | Out-Null }
    $url = "$Base/" + ($Remote -replace ' ', '%20')
    $target = Join-Path (Get-Location) $Local
    if ($url.StartsWith('file:')) {
        Copy-Item -LiteralPath ([Uri]$url).LocalPath -Destination $target -Force
    } else {
        Invoke-WebRequest -Uri $url -OutFile $target -UseBasicParsing
    }
}

Write-Host "Creating '$Name' (Scrava Core $Ref)..."
New-Item -ItemType Directory -Force $Name | Out-Null
Set-Location $Name

# Files taken from Scrava Core at the pinned ref
Get-Remote 'main.py' 'main.py'
Get-Remote 'config/scrava.toml.example' 'config/scrava.toml'
Get-Remote 'examples/streamlit/config.toml.example' '.streamlit/config.toml'
foreach ($f in 'User Local', 'UserSources', 'NetsuiteIntermediateDB', 'NetSuiteCredentials', 'NetsuiteLink', 'MailLogin') {
    Get-Remote "examples/env/$f.env.example" "LoginDB/$f.env.example"
}

$toml = [System.IO.File]::ReadAllText((Join-Path (Get-Location) 'config/scrava.toml'))
$toml = $toml -replace '(?m)^profile_package = .*$', "profile_package = `"$Pkg`""
$toml = $toml -replace '(?m)^name = "Scrava"', "name = `"$Title`""
$toml = $toml -replace '(?m)^default_ref = .*$', "default_ref = `"$Ref`""
Write-Text 'config/scrava.toml' $toml

# Profile package
foreach ($d in 'pages', 'modules', 'operations') { Write-Text "$Pkg/$d/__init__.py" '' }
foreach ($d in 'queries', 'assets') { Write-Text "$Pkg/$d/.gitkeep" '' }
New-Item -ItemType Directory -Force 'tests/profile', 'Data' | Out-Null

Write-Text "$Pkg/__init__.py" "from .profile import PROFILE`n`n__all__ = [`"PROFILE`"]`n"

Write-Text "$Pkg/profile.py" @"
"""Manifest for the $Name profile."""

from scrava_core.api import ProfileManifest

PROFILE = ProfileManifest(
    id="$Name",
    name="$Title",
    core_version=">=0.14,<1.0",
    page_packages=("$Pkg.pages",),
    operation_packages=("$Pkg.operations",),
    home_page="profile.home",
    enabled_integrations=(),
    module_packages=("$Pkg.modules",),
    query_directory="queries",
    assets_directory="assets",
)
"@

Write-Text "$Pkg/pages/home.py" @"
"""Landing page for the $Name profile."""

import streamlit as st

PAGE_CONFIG = {
    "id": "profile.home",
    "title": "Inicio",
    "visible": 1,
    "MinRolAccess": 0,
    "priority": 1,
}


def Show() -> None:
    st.title("$Title")
    st.write("Perfil creado con scripts/new-profile. Agrega paginas en pages/.")
"@

Write-Text 'tests/profile/test_smoke.py' @"
"""Smoke tests: the manifest loads and the home page is importable."""

import importlib

from $Pkg import PROFILE


def test_manifest():
    assert PROFILE.id == "$Name"
    assert PROFILE.home_page == "profile.home"


def test_home_page_config():
    page = importlib.import_module("$Pkg.pages.home")
    assert page.PAGE_CONFIG["id"] == "profile.home"
    assert callable(page.Show)
"@

# Project files
$dist = $Name -replace '_', '-'
Write-Text 'pyproject.toml' @"
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "scrava-profile-$dist"
version = "0.1.0"
requires-python = ">=3.13"
dependencies = [
    "scrava-core @ git+https://github.com/$Repo@$Ref",
]

[project.optional-dependencies]
dev = ["pytest>=9.0"]

[tool.setuptools.packages.find]
include = ["$Pkg*"]

[tool.pytest.ini_options]
testpaths = ["tests/profile"]
pythonpath = ["."]
"@

Write-Text '.gitignore' "LoginDB/`n*.env`nData/`n.venv/`n__pycache__/`n*.egg-info/`n.pytest_cache/`n!LoginDB/*.env.example`n"

Write-Text 'README.md' @"
# $Title

Scrava deployment generated by ``scripts/new-profile`` (core $Ref).

## Setup

``````powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item "LoginDB\User Local.env.example" "LoginDB\User Local.env"   # edit with real values
streamlit run main.py
pytest tests/profile -q
``````

Edit ``config/scrava.toml`` for your deployment. Real credentials live in
``LoginDB/*.env`` and are never committed. The profile code is in ``$Pkg/`` and
must import only ``scrava_core.api``.
"@

if ($Install) {
    Write-Host 'Installing dependencies...'
    python -m venv .venv
    & .\.venv\Scripts\python.exe -m pip install -q -e '.[dev]'
}

Write-Host @"

Done. Next steps:
  cd $Name
  python -m venv .venv; .\.venv\Scripts\Activate.ps1
  pip install -e ".[dev]"
  Copy-Item "LoginDB\User Local.env.example" "LoginDB\User Local.env"
  streamlit run main.py
"@

Set-Location -LiteralPath $Start
