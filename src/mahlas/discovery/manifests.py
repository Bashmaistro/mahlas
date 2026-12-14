"""Dependency manifests (ARCHITECTURE §8 step 4).

Each manifest yields the project's *own* names (package name, namespaces, module
path: candidates for SENSITIVE) and its *dependency* names (SAFE, unless they
share a sub-word with the project's own names, like ``@globex/ui-kit``).
"""

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import PurePath

MANIFEST_NAMES = frozenset(
    {"package.json", "pom.xml", "pyproject.toml", "go.mod", "Cargo.toml", "composer.json"}
)


@dataclass
class ManifestInfo:
    own: set[str] = field(default_factory=set)
    deps: set[str] = field(default_factory=set)

    def update(self, other: ManifestInfo) -> None:
        self.own |= other.own
        self.deps |= other.deps


def is_manifest(path: str) -> bool:
    name = PurePath(path).name
    return (
        name in MANIFEST_NAMES
        or name.endswith((".csproj", ".fsproj", ".vbproj"))
        or (name.startswith("requirements") and name.endswith(".txt"))
    )


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse(path: str, text: str) -> ManifestInfo:
    name = PurePath(path).name
    info = ManifestInfo()
    try:
        if name in ("package.json", "composer.json"):
            data = json.loads(text)
            if isinstance(data.get("name"), str):
                info.own.add(data["name"])
            for key in ("dependencies", "devDependencies", "peerDependencies",
                        "optionalDependencies", "require", "require-dev"):  # fmt: skip
                if isinstance(data.get(key), dict):
                    info.deps |= set(data[key])
        elif name.endswith((".csproj", ".fsproj", ".vbproj")):
            info.own.add(PurePath(path).stem)
            root = ET.fromstring(text)
            for el in root.iter():
                tag = _strip_ns(el.tag)
                if tag in ("RootNamespace", "AssemblyName", "PackageId") and el.text:
                    info.own.add(el.text.strip())
                elif tag == "PackageReference" and el.get("Include"):
                    info.deps.add(el.get("Include", ""))
                elif tag == "ProjectReference" and el.get("Include"):
                    info.own.add(PurePath(el.get("Include", "").replace("\\", "/")).stem)
        elif name == "pom.xml":
            root = ET.fromstring(text)
            for child in root:
                if _strip_ns(child.tag) in ("groupId", "artifactId") and child.text:
                    info.own.add(child.text.strip())
            for el in root.iter():
                if _strip_ns(el.tag) in ("dependency", "plugin", "parent"):
                    for sub in el:
                        if _strip_ns(sub.tag) in ("groupId", "artifactId") and sub.text:
                            info.deps.add(sub.text.strip())
        elif name == "pyproject.toml":
            data = tomllib.loads(text)
            proj = data.get("project", {})
            if isinstance(proj.get("name"), str):
                info.own.add(proj["name"])
            reqs = list(proj.get("dependencies", []))
            for group in proj.get("optional-dependencies", {}).values():
                reqs += list(group)
            for group in data.get("dependency-groups", {}).values():
                reqs += [r for r in group if isinstance(r, str)]
            for r in reqs:
                m = _REQ.match(r)
                if m:
                    info.deps.add(m.group(1))
            poetry = data.get("tool", {}).get("poetry", {})
            if isinstance(poetry.get("name"), str):
                info.own.add(poetry["name"])
            info.deps |= set(poetry.get("dependencies", {}))
        elif name == "go.mod":
            for line in text.splitlines():
                parts = line.split()
                if not parts:
                    continue
                if parts[0] == "module" and len(parts) > 1:
                    info.own.add(parts[1])
                elif "/" in parts[0] and not parts[0].startswith("//"):
                    info.deps.add(parts[0])
                elif parts[0] == "require" and len(parts) > 2:
                    info.deps.add(parts[1])
        elif name == "Cargo.toml":
            data = tomllib.loads(text)
            if isinstance(data.get("package", {}).get("name"), str):
                info.own.add(data["package"]["name"])
            for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                info.deps |= set(data.get(key, {}))
        elif name.startswith("requirements"):
            for line in text.splitlines():
                if line.strip().startswith(("#", "-")):
                    continue
                m = _REQ.match(line)
                if m:
                    info.deps.add(m.group(1))
    except (ValueError, ET.ParseError, tomllib.TOMLDecodeError, AttributeError, TypeError):
        pass  # a broken manifest only loses its hints
    return info


# Declarations naming the project's own namespaces / packages.
NAMESPACE_DECL = re.compile(
    r"^[ \t]*(?:namespace|package|module)[ \t]+([A-Za-z_][\w.\\]*)", re.MULTILINE
)
