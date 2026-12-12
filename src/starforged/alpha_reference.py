"""Browsable coverage and compact pinned passages for open adjudication."""

import re

from .alpha_rules import ADVANCE, COMPOSED, _EXPERIMENTAL, _PASSIVE
from .alpha_setup import STARSHIP
from .rules.tech import TECH_START


_NATIVE = {
    "starforged/moves/adventure/" + name for name in
    ("face_danger", "gather_information", "secure_an_advantage", "compel", "check_your_gear")
} | {
    "starforged/moves/quest/" + name for name in
    ("swear_an_iron_vow", "reach_a_milestone", "fulfill_your_vow", "forsake_your_vow")
}


def coverage(identity):
    if identity in _NATIVE or identity == TECH_START:
        return "native within supported contexts"
    if identity in _EXPERIMENTAL:
        return "experimental trigger, composed effects"
    if identity in COMPOSED or identity in _PASSIVE or identity in {
        f"{STARSHIP}/abilities/0", "starforged/assets/path/explorer/abilities/1",
    }:
        return "composed branches"
    return "reference only in open campaigns"


def catalogue(reference, query=""):
    words = query.casefold().split()
    result = []
    for identity in reference.ids():
        record = reference.get(identity)
        if (record.get("type") not in {"move", "asset", "oracle_rollable"} and "/abilities/" not in identity
            and not identity.startswith("starforged/truths/")):
            continue
        name = record.get("name") or identity.rsplit("/", 1)[-1]
        text = record.get("text") or record.get("description") or record.get("summary") or ""
        if not text and record.get("rows"):
            text = "\n".join(f"{row.get('min', '—')}–{row.get('max', '—')} {row.get('text', '')}"
                             for row in record["rows"])
        elif not text and identity.startswith("starforged/truths/") and record.get("options"):
            text = "\n".join(option["summary"] for option in record["options"])
        if all(word in f"{name} {identity} {text}".casefold() for word in words):
            result.append({"id": identity, "name": name, "coverage": coverage(identity), "text": text})
    return sorted(result, key=lambda row: (row["name"].casefold(), row["id"]))


_CURRENT_ALIASES = {
    "combat": "attack fight shoot strike defend foe ambush defeat combat weapon",
    "exploration": "travel explore scout wreck way survey advance route waypoint expedition flight fly",
    "connection": "talk trust meet help friend bond relationship connection ally persuade",
    "quest": "vow promise swear fulfill milestone quest commitment finish",
    "recover": "treat heal wounded rest comfort relax supplies scavenge resupply recover",
    "legacy": "upgrade buy acquire advance experience xp",
}


def relevant(reference, text, state):
    words = set(re.findall(r"[a-z]+", text.lower()))
    families = {name for name, aliases in _CURRENT_ALIASES.items() if words & set(aliases.split())}
    if state.alpha.combat and state.alpha.combat.status == "active":
        families.add("combat")
    if state.alpha.expedition and state.alpha.expedition.status == "active":
        families.add("exploration")
    if state.alpha.latest and state.alpha.latest.unresolved:
        families.add(state.alpha.latest.proposal.move_id.split("/")[2])
    if not families:
        families.add("quest")
    ids = sorted(_NATIVE | {identity for identity in COMPOSED if identity.split("/")[2] in families} | {
        ability for asset in state.character.assets for ability in asset.enabled_abilities
    })
    passages = {}
    for identity in ids:
        rule = reference.get(identity)
        passages[identity] = {"text": rule.get("text", ""), "coverage": coverage(identity)}
    cross = {identity for rule in passages.values()
             for identity in re.findall(r"\(id:([^)]+)\)", rule["text"])
             if identity.startswith("starforged/moves/")}
    for identity in sorted(cross - passages.keys()):
        try:
            rule = reference.get(identity)
        except KeyError:
            continue
        passages[identity] = {"text": rule.get("text", ""), "coverage": coverage(identity)}
    return passages
