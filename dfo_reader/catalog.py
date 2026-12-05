"""Source-derived character/job/skill catalog; never executes game scripts.

Only explicit ANI references are reported as references. A reference is not a
claim that a Squirrel skill's runtime state machine has been reconstructed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
import re
from typing import Any

from .animation import Animation, load_animation, resolve_reference
from .pvf import DirectorySource, PvfArchive, ScriptSource, ScriptToken, list_entries, normalize_path, token_sections
from .local_index import ScriptIconReference, ScriptReference, read_skill_metadata, walk_skill_references


@dataclass(frozen=True, slots=True)
class Character:
    id: str
    key: str
    name: str
    source_path: str
    registry_id: int | None = None


@dataclass(frozen=True, slots=True)
class Job:
    id: str
    index: int
    name: str
    source_path: str


@dataclass(frozen=True, slots=True)
class Skill:
    id: str
    name: str
    source_path: str
    registry_id: int | None = None
    job_indices: tuple[int, ...] = ()
    animation_paths: tuple[str, ...] = ()
    script_paths: tuple[str, ...] = ()
    status: str = "unsupported"
    note: str = ""
    raw_details: dict[str, Any] = field(default_factory=dict)
    icon_reference: ScriptIconReference | None = None
    required_level: int | None = None
    reference_graph: tuple[ScriptReference, ...] = ()
    referenced_animation_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Action:
    id: str
    name: str
    source_path: str
    animation_path: str
    status: str = "explicit-reference"


def _strings(tokens: tuple[ScriptToken, ...]) -> list[str]:
    return [str(t.value) for t in tokens if t.type in (6, 7, 8, 10) and isinstance(t.value, str)]


def _name(sections, fallback: str) -> str:
    for target in ("name", "name2", "job"):
        for section, values in sections:
            strings = _strings(values)
            if section == target and strings:
                return strings[0].strip("[]")
    return fallback


class Catalog:
    """Lazy source catalog. A game root, PVF path, or extracted script tree works."""

    def __init__(self, root: str | Path | ScriptSource, *, encoding: str = "utf-8"):
        if isinstance(root, (str, Path)):
            root = Path(root)
            if root.is_dir() and (root / "Script.pvf").is_file():
                self.source = PvfArchive(root / "Script.pvf", encoding=encoding)
            elif root.is_dir():
                self.source = DirectorySource(root, encoding=encoding)
            else:
                self.source = PvfArchive(root, encoding=encoding)
        else:
            self.source = root
        self._characters: tuple[Character, ...] | None = None
        self._sections: dict[str, list] = {}
        self._skills: dict[str, tuple[Skill, ...]] = {}
        self._actions: dict[str, tuple[Action, ...]] = {}
        self.warnings: list[str] = []

    def sections(self, path: str) -> list[tuple[str, tuple[ScriptToken, ...]]]:
        if path not in self._sections:
            self._sections[path] = token_sections(self.source.tokens(path))
        return self._sections[path]

    def characters(self) -> tuple[Character, ...]:
        if self._characters is not None:
            return self._characters
        registered: dict[str, int] = {}
        # Registry entries are authoritative. Never include APCs/monsters by
        # scanning every .chr in an archive that has a playable registry.
        for registry in ("character/character.lst", "character.lst"):
            if registry in self.source:
                for number, reference in list_entries(self.source.tokens(registry)):
                    path = resolve_reference(self.source, registry, reference)
                    if path and path.endswith(".chr"):
                        registered[path] = number
        if not registered:
            registered = {p: None for p in self.source.paths(".chr") if p.startswith("character/")}
            if registered:
                self.warnings.append("No playable character registry was found; character/*.chr sources are listed without claiming playability.")
        characters = []
        for path, number in registered.items():
            sections = self.sections(path)
            key = PurePosixPath(path).stem
            for name, tokens in sections:
                values = _strings(tokens)
                if name == "job" and values:
                    key = values[0].strip("[]").lower()
                    break
            characters.append(Character(path, key, _name(sections, key), path, number))
        self._characters = tuple(sorted(characters, key=lambda c: (c.registry_id is None, c.registry_id or 0, c.source_path)))
        return self._characters

    def _character(self, value: str | Character) -> Character:
        if isinstance(value, Character):
            return value
        for character in self.characters():
            if value in (character.id, character.key, character.source_path):
                return character
        raise KeyError(f"Unknown source character: {value}")

    def jobs(self, character: str | Character) -> tuple[Job, ...]:
        character = self._character(character)
        for name, values in self.sections(character.source_path):
            if name == "growtype name":
                return tuple(Job(f"{character.id}#growtype:{index}", index, label, character.source_path)
                             for index, label in enumerate(_strings(values)))
        return ()

    def actions(self, character: str | Character) -> tuple[Action, ...]:
        character = self._character(character)
        if character.id in self._actions:
            return self._actions[character.id]
        result = []
        for section, tokens in self.sections(character.source_path):
            index = 0
            for value in _strings(tokens):
                if not value.lower().endswith(".ani"):
                    continue
                path = resolve_reference(self.source, character.source_path, value)
                if path is None:
                    self.warnings.append(f"Unresolved character ANI reference: {character.source_path} [{section}] {value}")
                    continue
                label = section if index == 0 else f"{section} [{index}]"
                result.append(Action(f"{character.id}#{section}:{index}", label, character.source_path, path))
                index += 1
        self._actions[character.id] = tuple(result)
        return self._actions[character.id]

    def _skill_registry(self, character: Character) -> list[tuple[int | None, str, str]]:
        registries = []
        for section, tokens in self.sections(character.source_path):
            for reference in _strings(tokens):
                if reference.lower().endswith(".lst") and "skill" in (section + reference).lower():
                    resolved = resolve_reference(self.source, character.source_path, reference)
                    if resolved:
                        registries.append(resolved)
        key = character.key
        conventional = (f"skill/{key}skill.lst", f"skill/{key}.lst", f"skill/{key}/skill.lst", f"skill/{key}/{key}skill.lst")
        registries.extend(path for path in conventional if path in self.source)
        if "skill/skill.lst" in self.source:
            for _, reference in list_entries(self.source.tokens("skill/skill.lst")):
                name = PurePosixPath(reference.replace("\\", "/")).stem
                if name in (key, key + "skill"):
                    path = resolve_reference(self.source, "skill/skill.lst", reference)
                    if path:
                        registries.append(path)
        result = []
        seen = set()
        for registry in dict.fromkeys(registries):
            for number, reference in list_entries(self.source.tokens(registry)):
                path = resolve_reference(self.source, registry, reference)
                if path and path.endswith(".skl") and path not in seen:
                    result.append((number, path, registry))
                    seen.add(path)
        # Retain source-only skills absent from a registry, clearly without ID.
        prefix = f"skill/{key}/"
        for path in self.source.paths(".skl"):
            if path.startswith(prefix) and path not in seen:
                result.append((None, path, ""))
                seen.add(path)
        return result

    def skills(self, character: str | Character, job: Job | int | str | None = None) -> tuple[Skill, ...]:
        character = self._character(character)
        if character.id not in self._skills:
            self._skills[character.id] = tuple(self._skill(character, number, path, registry)
                                               for number, path, registry in self._skill_registry(character))
        result = self._skills[character.id]
        if job is None or job == "all":
            return result
        if isinstance(job, Job):
            index = job.index
        elif isinstance(job, int):
            index = job
        else:
            matching = next((j for j in self.jobs(character) if job in (j.id, j.name)), None)
            if matching is None:
                raise KeyError(f"Unknown source job: {job}")
            index = matching.index
        # Unknown membership stays visible and is marked in raw_details.
        return tuple(skill for skill in result if not skill.raw_details["job_membership_known"] or index in skill.job_indices)

    def _skill(self, character: Character, number: int | None, path: str, registry: str) -> Skill:
        sections = self.sections(path)
        icon, required_level, learning_fields, icon_diagnostics = read_skill_metadata(self.source, path, sections)
        graph, graph_diagnostics = walk_skill_references(self.source, path)
        animations, scripts, unresolved = [], [], []
        raw = {"registry_path": registry, "job_membership_known": False, "source_sections": {}}
        jobs = ()
        skill_type = ""
        for name, tokens in sections:
            values = tuple(t.value for t in tokens if t.type != 9)
            if name in ("type", "skill fitness growtype", "growtype maximum level", "skill fitness second growtype", "second growtype maximum level"):
                raw["source_sections"][name] = values
            if name == "type" and values:
                skill_type = str(values[0]).strip("[]").lower()
            if name == "skill fitness growtype":
                jobs = tuple(v for v in values if isinstance(v, int))
                raw["job_membership_known"] = True
            elif name == "growtype maximum level" and not raw["job_membership_known"]:
                jobs = tuple(i for i, value in enumerate(values) if isinstance(value, (int, float)) and value > 0)
                raw["job_membership_known"] = bool(values)
            for reference in _strings(tokens):
                suffix = PurePosixPath(reference.replace("\\", "/")).suffix.lower()
                if suffix not in (".ani", ".nut"):
                    continue
                resolved = resolve_reference(self.source, path, reference)
                if resolved is None:
                    unresolved.append({"section": name, "reference": reference})
                elif suffix == ".ani":
                    animations.append(resolved)
                else:
                    scripts.append(resolved)
        animations = tuple(dict.fromkeys(animations))
        scripts = tuple(dict.fromkeys(scripts))
        raw["unresolved_references"] = unresolved
        raw["skill_type"] = skill_type
        raw["learning_fields"] = learning_fields
        raw["local_reference_diagnostics"] = icon_diagnostics + graph_diagnostics
        referenced = tuple(dict.fromkeys(reference.resolved_path for reference in graph
            if reference.resolved_path and reference.kind == "act_ani"))
        if skill_type == "passive":
            status = "passive"
            note = "Passive skill source; no active animation sequence is asserted."
        elif animations:
            status = "explicit-references"
            note = "Explicit ANI references from this SKL are available individually; runtime state order and speed modifiers are not simulated."
        elif referenced:
            status = "act-references"
            note = "ACT/OBJ explicitly refers to these ANI files. They are independent inspection choices; ACT branch order, offsets and state control are not executed or concatenated."
        elif scripts:
            status = "dynamic-script"
            note = "The skill references Squirrel scripts. Their runtime animation state machine is not executed."
        else:
            status = "unsupported"
            note = "The SKL does not explicitly reference a playable ANI sequence. Filename matches are not treated as skill choreography."
        return Skill(path, _name(sections, PurePosixPath(path).stem), path, number, jobs,
                     animations, scripts, status, note, raw, icon, required_level, graph, referenced)

    def animation_paths(self, character: str | Character | None = None, skill: Skill | str | None = None) -> tuple[str, ...]:
        if skill is not None:
            if isinstance(skill, Skill):
                return skill.animation_paths
            if character is None:
                raise ValueError("A character is required when resolving a skill ID.")
            return next(s.animation_paths for s in self.skills(character) if s.id == skill)
        if character is None:
            return self.source.paths(".ani")
        character = self._character(character)
        folder = str(PurePosixPath(character.source_path).parent) + "/"
        result = [action.animation_path for action in self.actions(character)]
        result.extend(path for path in self.source.paths(".ani") if path.startswith(folder))
        return tuple(dict.fromkeys(result))

    def animation(self, path: str) -> Animation:
        return load_animation(self.source, path)

    def skill_source(self, skill: Skill | str) -> str:
        return self.source.get_text(skill.source_path if isinstance(skill, Skill) else normalize_path(skill))
