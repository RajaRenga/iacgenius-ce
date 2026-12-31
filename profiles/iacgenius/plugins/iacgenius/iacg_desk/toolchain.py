"""Which providers may run, and how terraform/tofu is started.

`terraform validate` executes provider binaries and `terraform init` downloads what the project names, so the
project does not get to choose freely: only the HashiCorp providers listed here can be installed (Terraform's
own provider_installation setting enforces it), and modules must be local directories of the mission.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import tool_env

PROVIDER_SOURCE = {"aws": "hashicorp/aws", "azure": "hashicorp/azurerm", "gcp": "hashicorp/google"}
ALLOWED = ("archive", "aws", "awscc", "azuread", "azurerm", "cloudinit", "google", "google-beta", "helm",
           "kubernetes", "local", "null", "random", "time", "tls")
HOSTS = {"terraform": "registry.terraform.io", "tofu": "registry.opentofu.org"}
VERSION_RE = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[a-z]+\d*)?")


def binary(iac_tool: str) -> str:
    return "tofu" if iac_tool == "opentofu" else "terraform"


def check_version(version: str) -> str:
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError(f"{version!r} is not an exact version such as 6.58.0")
    return version


def check_provider(provider: str, version: str) -> str:
    """The registry source of a desk provider; refuses any other provider or an inexact version."""
    if provider not in PROVIDER_SOURCE:
        raise ValueError(f"unknown provider {provider!r}; use one of: {', '.join(PROVIDER_SOURCE)}")
    check_version(version)
    return PROVIDER_SOURCE[provider]


def allowed_sources() -> list[str]:
    return [f"{host}/hashicorp/{name}" for host in HOSTS.values() for name in ALLOWED]


def environment(cache: Path, scratch: Path) -> dict:
    """tool_env() plus a CLI config written by the desk, so neither the project nor a user-level terraform
    config can add a provider source or a development override."""
    config = scratch / "terraform.rc"
    include = ", ".join(json.dumps(s) for s in allowed_sources())
    config.write_text(f"disable_checkpoint = true\nprovider_installation {{\n  direct {{\n    include = [{include}]\n  }}\n}}\n",
                      encoding="utf-8")
    cache.mkdir(parents=True, exist_ok=True)
    return tool_env(TF_PLUGIN_CACHE_DIR=str(cache), TF_CLI_CONFIG_FILE=str(config), GIT_ALLOW_PROTOCOL="none")


def offline(env: dict) -> dict:
    """For `terraform get`: a remote module cannot be downloaded, only local directories resolve."""
    dead = "http://127.0.0.1:9"
    return {**env, "HTTP_PROXY": dead, "HTTPS_PROXY": dead, "NO_PROXY": ""}


def module_problems(root: Path) -> list[str]:
    """Modules Terraform resolved to anything but a directory inside the mission."""
    record = root / ".terraform" / "modules" / "modules.json"
    if not record.is_file():
        return []
    problems, base = [], root.resolve()
    for module in json.loads(record.read_text(encoding="utf-8")).get("Modules", []):
        if not module.get("Key"):
            continue  # the root module
        source = str(module.get("Source", ""))
        where = (root / str(module.get("Dir", ""))).resolve()
        if not source.startswith(("./", "../")) or not where.is_relative_to(base) or ".terraform" in where.relative_to(base).parts:
            problems.append(f"module {module['Key']} uses {source!r}; only directories of this mission are allowed")
    return problems


def provider_problems(selections: dict, pinned: dict) -> list[str]:
    """Selected providers that are outside the list, or at another version than the agreed one."""
    allowed = set(allowed_sources())
    wanted = {PROVIDER_SOURCE[name]: version for name, version in pinned.items() if name in PROVIDER_SOURCE}
    problems = []
    for source, version in sorted(selections.items()):
        agreed = wanted.get(source.partition("/")[2])
        if source not in allowed:
            problems.append(f"provider {source} is not one this desk runs")
        elif agreed and version != agreed:
            problems.append(f"provider {source} resolved to {version}; the agreed version is {agreed}: "
                            f'set version = "{agreed}" in required_providers')
    return problems
