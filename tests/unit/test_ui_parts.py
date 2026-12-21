"""The window's parts without a window: settings, Ollama, the file area (ARCHITECTURE §10.6)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from mahlas.core.transform import Transformer
from mahlas.shadow.workspace import build_shadow
from mahlas.ui import files, ollama, settings
from mahlas.ui.controller import Controller

URL = "http://127.0.0.1:11434"


def test_settings_are_kept_per_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAHLAS_SETTINGS_DIR", str(tmp_path / "s"))
    assert settings.load() == {}
    settings.save(model="m:1")
    settings.save(base_url="http://x", model=None)
    assert settings.load() == {"model": "m:1", "base_url": "http://x"}
    (tmp_path / "s" / "settings.json").write_text("{broken", encoding="utf-8")
    assert settings.load() == {}


def test_the_projects_model_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAHLAS_SETTINGS_DIR", str(tmp_path / "s"))
    c = Controller(tmp_path, None, lambda k, d: None)
    with pytest.raises(RuntimeError, match="Modeller"):
        c.backend(tmp_path)
    settings.save(model="chosen:1")
    assert c.backend(tmp_path).model == "chosen:1"
    (tmp_path / "mahlas.toml").write_text(
        '[llm]\nbackend = "ollama"\nbase_url = "http://127.0.0.1:11500"\nmodel = "own:2"\n',
        encoding="utf-8",
    )
    assert c.backend(tmp_path).model == "own:2"


@respx.mock
def test_ollama_models_are_listed_and_deleted() -> None:
    respx.get(f"{URL}/api/version").respond(json={"version": "0.9.1"})
    respx.get(f"{URL}/api/tags").respond(
        json={
            "models": [
                {"name": "b:1", "size": 5, "details": {"parameter_size": "9B"}},
                {"name": "a:1", "size": 7},
            ]
        }  # fmt: skip
    )
    gone = respx.delete(f"{URL}/api/delete").respond(json={})
    assert ollama.version(URL) == "0.9.1"
    assert [m["name"] for m in ollama.installed(URL)] == ["a:1", "b:1"]
    assert ollama.installed(URL)[1]["params"] == "9B"
    ollama.delete("a:1", URL)
    assert json.loads(gone.calls[0].request.content)["model"] == "a:1"


@respx.mock
def test_no_server_is_no_version() -> None:
    respx.get(f"{URL}/api/version").mock(side_effect=httpx.ConnectError("no"))
    assert ollama.version(URL) is None


@pytest.mark.parametrize(
    ("name", "repo", "tag"),
    [
        ("qwen2.5:7b", "library/qwen2.5", "7b"),
        ("x", "library/x", "latest"),
        ("user/m:q4", "user/m", "q4"),
    ],  # fmt: skip
)
def test_registry_names(name: str, repo: str, tag: str) -> None:
    assert ollama.split_name(name) == (repo, tag)


@respx.mock
def test_the_download_size_is_known_before_pulling() -> None:
    respx.get(f"{ollama.REGISTRY}/v2/library/m/manifests/9b").respond(
        json={"config": {"size": 10}, "layers": [{"size": 1000}, {"size": 90}]}
    )
    respx.get(f"{ollama.REGISTRY}/v2/library/none/manifests/latest").respond(404)
    assert ollama.remote_size("m:9b") == 1100
    assert ollama.remote_size("none") is None


@respx.mock
def test_pull_reports_progress_and_errors() -> None:
    lines = [
        {"status": "pulling manifest"},
        {"status": "pulling a", "digest": "a", "total": 100, "completed": 50},
        {"status": "pulling b", "digest": "b", "total": 100, "completed": 100},
        {"status": "pulling a", "digest": "a", "total": 100, "completed": 100},
        {"status": "success"},
    ]
    body = "\n".join(json.dumps(x) for x in lines)
    respx.post(f"{URL}/api/pull").respond(text=body)
    seen: list[tuple[float | None, str]] = []
    assert ollama.pull("m", lambda f, s: seen.append((f, s)), url=URL)
    assert seen[0] == (None, "pulling manifest")
    assert [f for f, _ in seen[1:4]] == [0.5, 0.75, 1.0]
    respx.post(f"{URL}/api/pull").respond(text='{"error": "file does not exist"}')
    with pytest.raises(RuntimeError, match="does not exist"):
        ollama.pull("m", lambda f, s: None, url=URL)
    respx.post(f"{URL}/api/pull").respond(text=body)
    assert not ollama.pull("m", lambda f, s: None, url=URL, cancelled=lambda: True)


def test_free_space_of_a_folder_that_does_not_exist_yet(tmp_path: Path) -> None:
    assert ollama.free_bytes(tmp_path / "a" / "b") > 0


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / "src" / "globex.py").write_text("print('Globex')\n" * 3, encoding="utf-8")
    (p / ".env").write_text("KEY=supersecretvalue\n", encoding="utf-8")
    (p / "service-account.json").write_text("{}", encoding="utf-8")
    (p / "img.bin").write_bytes(b"\x00\x01")
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    return p


@pytest.mark.parametrize("rel", ["../outside.txt", "src/../../outside.txt", "", "src"])
def test_only_files_inside_the_project_are_read(proj: Path, rel: str) -> None:
    assert "text" not in files.read(proj, rel, "real", None)
    assert files.inside(proj, rel) is None


def test_absolute_paths_are_refused(proj: Path) -> None:
    assert files.inside(proj, str((proj.parent / "outside.txt").resolve())) is None


@pytest.mark.parametrize("rel", [".env", "service-account.json"])
def test_credentials_are_never_displayed(proj: Path, rel: str) -> None:
    for view in ("real", "claude"):
        got = files.read(proj, rel, view, None)
        assert "text" not in got
        assert "secret" not in json.dumps(got)
    assert (
        next(f for f in files.tree(proj, None, None)["files"] if f["path"] == rel)["state"]
        == "never"
    )


def test_real_and_claude_views(proj: Path) -> None:
    t = Transformer(b"k" * 32)
    t.add_term("Globex", "org")
    sh = build_shadow(proj, t, ["src/globex.py"], proj.parent / "sh")
    assert files.read(proj, "src/globex.py", "real", sh)["text"].startswith("print('Globex')")
    seen = files.read(proj, "src/globex.py", "claude", sh)
    assert "Globex" not in seen["text"]
    assert "globex" not in seen["shadow_path"].lower()
    assert "görmedi" in files.read(proj, "img.bin", "claude", sh)["note"]
    assert "İkili" in files.read(proj, "img.bin", "real", sh)["note"]
    tree = {f["path"]: f["state"] for f in files.tree(proj, sh, None)["files"]}
    assert tree["src/globex.py"] == "given"
    assert tree["img.bin"] == ""


def test_new_files_of_a_plan_are_in_the_tree(proj: Path) -> None:
    from types import SimpleNamespace

    plan: Any = [SimpleNamespace(real="src/new.py", kind="create")]
    got = {f["path"]: f["change"] for f in files.tree(proj, None, plan)["files"]}
    assert got["src/new.py"] == "create"
