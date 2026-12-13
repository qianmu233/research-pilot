"""Discover and pin Agent Skills independently from executable tool grants."""
from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path, PurePosixPath

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CAPABILITIES = {"documents", "erp", "sandbox"}
MAX_INSTRUCTIONS = 10_000
MAX_RESOURCE = 4096


def is_link(path: Path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def bounded(path, byte_limit):
    with path.open("rb") as file:
        raw = file.read(byte_limit + 1)
    if len(raw) > byte_limit:
        raise ValueError("SKILL_FILE_TOO_LARGE")
    return raw


def parse_skill(path):
    import yaml

    raw = bounded(path, MAX_INSTRUCTIONS)
    text = raw.decode("utf-8")
    boundary = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n(.*)\Z", text, re.DOTALL)
    if not boundary or not boundary[2].strip() or len(boundary[1]) > 3000:
        raise ValueError("SKILL_FRONT_MATTER_INVALID")

    class UniqueFields(yaml.SafeLoader):
        pass

    def mapping(loader, node):
        pairs = loader.construct_pairs(node)
        if any(not isinstance(key, str) for key, _ in pairs) or len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("SKILL_DUPLICATE_FIELD")
        return dict(pairs)

    UniqueFields.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        data = yaml.load(boundary[1], Loader=UniqueFields)
    except yaml.YAMLError:
        raise ValueError("SKILL_FRONT_MATTER_INVALID") from None
    if not isinstance(data, dict):
        raise TypeError("SKILL_FRONT_MATTER_INVALID")
    name, description = data.get("name"), data.get("description")
    if (not isinstance(name, str) or len(name) > 64 or not NAME.fullmatch(name) or name != path.parent.name
            or not isinstance(description, str) or not description.strip() or len(description) > 1024):
        raise ValueError("SKILL_METADATA_INVALID")
    metadata = data.get("metadata", {})
    if not isinstance(metadata, dict) or any(not isinstance(value, str) for value in metadata.values()):
        raise ValueError("SKILL_METADATA_INVALID")
    keywords = [term.strip().casefold() for term in metadata.get("researchpilot-keywords", "").split(",")
                if term.strip()]
    priority = int(metadata.get("researchpilot-priority", "0"))
    value = {"name": name, "description": description, "version": metadata.get("version", "1"),
             "sha256": hashlib.sha256(raw).hexdigest(), "keywords": keywords, "priority": priority}
    return value, boundary[2].strip()


class SkillRegistry:
    def __init__(self, root: Path, disabled=()):
        self.root = root.resolve(strict=True)
        self.disabled = frozenset(disabled)
        self.lock = threading.RLock()
        self.skills = {}
        self.diagnostics = []
        self.changes = []
        manifest = self.root / "policy.json"
        if is_link(manifest):
            raise ValueError("SKILL_POLICY_LINK")
        self.policy = json.loads(bounded(manifest, 16_384)) if manifest.is_file() else {}
        for name, entry in self.policy.items():
            if not NAME.fullmatch(name) or entry.get("capability") not in CAPABILITIES:
                raise ValueError("SKILL_POLICY_INVALID")
        self.refresh()

    def refresh(self):
        found, diagnostics = {}, []
        with self.lock:
            for directory in sorted(self.root.iterdir()):
                if not directory.is_dir():
                    continue
                try:
                    path = directory / "SKILL.md"
                    if is_link(directory) or is_link(path) or not path.is_file():
                        raise ValueError("SKILL_UNSAFE_OR_MISSING_ENTRY")
                    meta, _ = parse_skill(path)
                    if meta["name"] in found:
                        raise ValueError("SKILL_DUPLICATE_NAME")
                    found[meta["name"]] = meta
                except (OSError, ValueError, TypeError) as exc:
                    code = str(exc) if re.fullmatch(r"SKILL_[A-Z_]+", str(exc)) else "SKILL_FILE_INVALID"
                    diagnostics.append({"directory": directory.name, "code": code})
            for name in sorted(self.skills.keys() | found.keys()):
                old = self.skills.get(name, {}).get("sha256")
                new = found.get(name, {}).get("sha256")
                if old != new:
                    self.changes.append({"name": name, "before": old, "after": new})
            self.skills = found
            self.diagnostics = diagnostics
            self.changes = self.changes[-100:]

    def catalog(self):
        with self.lock:
            return [{key: item[key] for key in ("name", "description", "version", "sha256")}
                    | {"enabled": name not in self.disabled, "capability": self.capability(name)}
                    for name, item in self.skills.items()]

    def capability(self, name):
        return self.policy.get(name, {}).get("capability", "documents")

    def select(self, text, requested="auto"):
        with self.lock:
            if requested == "default":
                return None, {"reason": "explicit_default", "candidates": []}
            if requested != "auto":
                if requested not in self.skills or requested in self.disabled:
                    raise ValueError("SKILL_UNAVAILABLE")
                return requested, {"reason": "explicit", "candidates": []}
            scores = []
            for name, meta in self.skills.items():
                if name in self.disabled:
                    continue
                score = sum(self._matches(term, text) for term in meta["keywords"])
                if score:
                    scores.append((score, meta["priority"], name))
            scores.sort(key=lambda item: (-item[0], -item[1], item[2]))
            return (scores[0][2] if scores else None,
                    {"reason": "keyword_match" if scores else "legacy_fallback",
                     "candidates": [{"name": name, "score": score} for score, _, name in scores]})

    @staticmethod
    def _matches(term, text):
        return (bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text.casefold()))
                if term.isascii() else term in text.casefold())

    def resource(self, name, relative):
        allowed = self.policy.get(name, {}).get("resources", {})
        path = PurePosixPath(relative)
        if (name not in self.skills or name in self.disabled or relative not in allowed or path.is_absolute()
                or len(path.parts) != 2 or path.parts[0] not in {"references", "assets"}
                or ".." in path.parts or "\\" in relative):
            raise ValueError("SKILL_RESOURCE_NOT_ALLOWED")
        root = self.root / name
        target = root.joinpath(*path.parts)
        if any(is_link(p) for p in (root, target.parent, target)) or not target.resolve().is_relative_to(root):
            raise ValueError("SKILL_RESOURCE_NOT_ALLOWED")
        raw = bounded(target, MAX_RESOURCE)
        return {"path": relative, "sha256": hashlib.sha256(raw).hexdigest(), "text": raw.decode("utf-8")}

    def context(self, name, question, route, *, preload=False):
        with self.lock:
            meta, instructions = self.pinned(name)
            resources = [self.resource(name, path) for path, words in
                         self.policy.get(name, {}).get("resources", {}).items()
                         if any(self._matches(word, question) for word in words)]
            prompt = {"selected": name, "execution": instructions, "resources": resources}
            if preload:
                prompt["all_instructions"] = {other: self.pinned(other)[1]
                                               for other in self.skills if other != name and other not in self.disabled}
            return {"name": name, "version": meta["version"], "sha256": meta["sha256"], "route": route,
                    "capability": self.capability(name), "loading": "preload" if preload else "progressive",
                    "prompt_bytes": len(json.dumps(prompt, ensure_ascii=False).encode()), "prompt": prompt}

    def pinned(self, name):
        directory = self.root / name
        path = directory / "SKILL.md"
        if name not in self.skills or name in self.disabled or is_link(directory) or is_link(path):
            raise ValueError("SKILL_UNAVAILABLE")
        meta, instructions = parse_skill(path)
        if meta["sha256"] != self.skills[name]["sha256"]:
            raise ValueError("SKILL_CHANGED_REFRESH_REQUIRED")
        return meta, instructions
