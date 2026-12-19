from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from mahlas.discovery.gitmeta import parse_remote
from mahlas.discovery.manifests import parse
from mahlas.discovery.scanner import Decision, Scanner
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.vault.store import Vault

FIXTURE = Path(__file__).parent.parent / "fixtures" / "repos" / "globex-loans"


def git(repo: Path, *args: str) -> None:
    env_args = ["-c", "user.name=Işıl Yılmaz", "-c", "user.email=isil.yilmaz@globex-internal.net"]
    subprocess.run(["git", "-C", str(repo), *env_args, *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    dst = tmp_path / "repo"
    shutil.copytree(FIXTURE, dst, ignore=shutil.ignore_patterns(".mahlas"))
    (dst / "package.json").write_text(
        '{"name": "@globex/loans-web", "dependencies": {"zustand": "4", "@globex/ui-kit": "1"}}'
    )
    (dst / "src" / "Kasirga.Core").mkdir()
    (dst / "src" / "Kasirga.Core" / "Svc.cs").write_text(
        'namespace Velocorp.Kasirgasvc;\nclass Svc { string password = "Zq9!fake-Secret"; }\n'
    )
    git(dst, "init", "-q")
    git(dst, "add", "-A")
    git(dst, "commit", "-qm", "init")
    git(
        dst, "remote", "add", "origin", "git@git.megacorp-internal.net:retail-team/globex-loans.git"
    )
    return dst


def scanner(repo: Path) -> tuple[Scanner, Vault]:
    vault = Vault(repo / ".mahlas" / "vault.db")
    return Scanner(repo, vault, get_vocabulary()), vault


def decisions(report_list: list[Decision]) -> dict[str, tuple[str, str]]:
    return {d.norm: (d.decision, d.source) for d in report_list}


def test_scan_classifies_identities_and_names(repo: Path) -> None:
    s, vault = scanner(repo)
    r = s.run()
    d = decisions(r.decisions)
    assert d["globex"][0] == "sensitive"  # own package name, namespaces, repo name
    assert d["velocorp"] == ("sensitive", "manifest")  # namespace root
    assert d["kasirgasvc"] == ("sensitive", "manifest")
    assert d["megacorp"] == ("sensitive", "git")  # private git host
    assert d["yilmaz"][0] == "sensitive"  # git author surname (folded norm)
    assert d["işil"][0] == "sensitive"  # git author first name
    assert d["zustand"] == ("safe", "manifest")
    assert d["initech"] == ("unknown", "scan")
    assert "loan" not in d and "interest" not in d  # ordinary words are not stored
    vault.close()


def test_snippets_never_store_secrets(repo: Path) -> None:
    s, vault = scanner(repo)
    s.run()
    vault.close()
    raw = b"".join(p.read_bytes() for p in (repo / ".mahlas").glob("vault.db*"))
    assert b"Zq9!fake-Secret" not in raw
    assert b"Kx9!fake-Pass" not in raw


def test_incremental_and_removed_files(repo: Path) -> None:
    s, vault = scanner(repo)
    first = s.run()
    again = s.run()
    assert again.files_scanned == 0 and again.files_unchanged == first.files_scanned
    (repo / "README.md").write_text("Plain notes about Frobnitz.\n")
    (repo / "src" / "Kasirga.Core" / "Svc.cs").unlink()
    third = s.run()
    assert third.files_scanned == 1 and third.files_removed == 1
    d = decisions(third.decisions)
    assert "frobnitz" in d and "kasirgasvc" not in d
    vault.close()


def test_changed_only(repo: Path) -> None:
    s, vault = scanner(repo)
    s.run()
    (repo / "new.md").write_text("Mention of Quuxcorp\n")
    r = s.run(changed_only=True)
    assert r.files_scanned == 1 and r.files_removed == 0
    assert "quuxcorp" in decisions(r.decisions)
    vault.close()


def test_manifest_parsers() -> None:
    csproj = """<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><RootNamespace>Globex.Loans</RootNamespace>
    </PropertyGroup><ItemGroup><PackageReference Include="Newtonsoft.Json" Version="13" />
    <ProjectReference Include="..\\Globex.Core\\Globex.Core.csproj" /></ItemGroup></Project>"""
    info = parse("src/Globex.Loans.Api.csproj", csproj)
    assert {"Globex.Loans", "Globex.Loans.Api", "Globex.Core"} <= info.own
    assert info.deps == {"Newtonsoft.Json"}
    pom = """<project xmlns="http://maven.apache.org/POM/4.0.0"><groupId>com.globex</groupId>
    <artifactId>loans</artifactId><dependencies><dependency><groupId>org.slf4j</groupId>
    <artifactId>slf4j-api</artifactId></dependency></dependencies></project>"""
    info = parse("pom.xml", pom)
    assert info.own == {"com.globex", "loans"} and {"org.slf4j", "slf4j-api"} <= info.deps
    info = parse(
        "go.mod", "module git.globex.net/loans\n\nrequire (\n\tgithub.com/pkg/errors v0.9.1\n)\n"
    )
    assert info.own == {"git.globex.net/loans"} and "github.com/pkg/errors" in info.deps
    info = parse("requirements-dev.txt", "pytest>=8\n# comment\n-e .\nhttpx[http2]==0.27\n")
    assert info.deps == {"pytest", "httpx"}
    assert parse("package.json", "{broken").own == set()


def test_parse_remote() -> None:
    assert parse_remote("git@github.com:Org/repo.git") == ("github.com", ["Org", "repo"])
    assert parse_remote("https://user@git.corp.net/team/sub/repo") == (
        "git.corp.net",
        ["team", "sub", "repo"],
    )


def test_embedded_base64_is_not_a_source_of_terms(repo: Path) -> None:
    """An image inlined in an SVG is one huge line of random letters: no terms, no long wait."""
    import base64
    import random
    import time

    blob = base64.b64encode(random.Random(1).randbytes(700_000)).decode()
    svg = f'<svg id="kestrelon"><image href="data:image/png;base64,{blob}"/></svg>'
    scan, _ = scanner(repo)
    t0 = time.monotonic()
    terms, ctx, _ = scan.scan_text("a.svg", svg)
    assert time.monotonic() - t0 < 5
    assert "kestrelon" in terms  # the text around the blob still counts
    assert len(terms) < 10
    assert all(len(snippet) <= 200 for _, _, snippet in ctx)


def test_dependency_lock_files_are_skipped(repo: Path) -> None:
    """Checksums in lock files look like thousands of unknown words."""
    (repo / "package-lock.json").write_text('{"integrity": "sha512-kestrelonQzv=="}', "utf-8")
    git(repo, "add", "-A")
    scan, _ = scanner(repo)
    assert "kestrelon" not in {d.norm[:9] for d in scan.run().decisions}


def test_a_dependency_written_joined_is_not_an_own_name(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        '{"name": "quolter", "dependencies": {"zorble-kit": "1"}}', encoding="utf-8"
    )
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "package.json").write_text('{"name": "zorblekit"}', encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    scan, _ = scanner(tmp_path)
    got = decisions(scan.run().decisions)
    assert got["quolter"][0] == "sensitive"
    assert got["zorblekit"][0] != "sensitive"
