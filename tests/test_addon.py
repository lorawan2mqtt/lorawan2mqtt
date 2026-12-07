"""The repository as Home Assistant reads it: repository.yaml at the root, the
add-on folder with the required keys of config.yaml, a Dockerfile that builds
from its own folder."""
import pathlib
import re
import subprocess
import sys

import pytest

yaml = pytest.importorskip("yaml")
ROOT = pathlib.Path(__file__).parent.parent


def test_repository_file_at_the_root():
    repo = yaml.safe_load((ROOT / "repository.yaml").read_text(encoding="utf-8"))
    assert repo["name"]                                # the only required key
    assert repo["url"].startswith("https://")


def test_addon_config_required_keys():
    cfg = yaml.safe_load((ROOT / "addon" / "config.yaml").read_text(encoding="utf-8"))
    for key in ("name", "version", "slug", "description", "arch"):
        assert cfg.get(key), key
    assert isinstance(cfg["version"], str)             # quoted, not a number
    assert re.fullmatch(r"[A-Za-z0-9_.-]+", cfg["slug"])
    assert set(cfg["arch"]) == {"aarch64", "amd64"}    # the base image's platforms
    assert cfg["init"] is False and cfg["uart"] is True
    assert "mqtt:need" in cfg["services"]
    assert set(cfg["options"]) == set(cfg["schema"])


def test_addon_folder_is_found_by_the_supervisor():
    # Found at any depth, except hidden folders and folders named rootfs.
    folder = ROOT / "addon"
    assert not folder.name.startswith(".") and folder.name != "rootfs"
    assert not (folder / "build.yaml").exists()        # deprecated


def test_dockerfile_builds_from_its_folder_with_a_fixed_base():
    docker = (ROOT / "addon" / "Dockerfile").read_text(encoding="utf-8")
    froms = re.findall(r"(?m)^FROM\s+(\S+)", docker)
    assert froms == ["ghcr.io/home-assistant/base-python:3.13-alpine3.24"]
    for line in re.findall(r"(?m)^(?:COPY|ADD)\s+(.*)$", docker):
        assert ".." not in line


def test_python_dash_m_lorawan2mqtt():
    import os
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    p = subprocess.run([sys.executable, "-m", "lorawan2mqtt", "--help"], capture_output=True,
                       text=True, env=env)
    assert p.returncode == 0 and "--mqtt-pass-file" in p.stdout
