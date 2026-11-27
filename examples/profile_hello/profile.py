"""Manifest for the hello profile."""

from scrava_core.api import ProfileManifest

PROFILE = ProfileManifest(
    id="hello",
    name="Hello Profile",
    core_version=">=0.14,<1.0",
    page_packages=("examples.profile_hello.pages",),
    operation_packages=(),
    home_page="profile.home",
    enabled_integrations=(),
    module_packages=(),
    query_directory="queries",
    assets_directory="assets",
)
