"""Bounded composed rules for open campaigns. Values come from pinned move text."""

from .alpha_setup import EXPLORER, PLAYABLE_ASSETS, SCAVENGER, WEAPON_MASTER, owned
from .alpha_state import AlphaCheckpoint, AlphaTrack
from .ordinary import ordinary_roll
from .quests import TurnRejected
from .rules.conditions import Impact, Meter
from .rules.momentum import finalize_momentum_roll
from .rules.progress import Rank, ProgressTrack, roll_progress
from .turn import HEAL, HEARTEN, RESUPPLY, QuestsLegacy
from .world import ChangeProperty, Transfer, Travel, WorldPlan
from .world_engine import accessible, apply_plan, evidence, travel


def move(family, name):
    return f"starforged/moves/{family}/{name}"


ENTER = move("combat", "enter_the_fray")
STRIKE = move("combat", "strike")
CLASH = move("combat", "clash")
DECISIVE = move("combat", "take_decisive_action")
UNDERTAKE = move("exploration", "undertake_an_expedition")
WAYPOINT = move("exploration", "explore_a_waypoint")
FINISH = move("exploration", "finish_an_expedition")
CONNECT = move("connection", "make_a_connection")
DEVELOP = move("connection", "develop_your_relationship")
ADVANCE = move("legacy", "advance")
INSPIRATION = f"{EXPLORER}/abilities/1"
BOND = move("connection", "forge_a_bond")
COMPOSED = (ENTER, STRIKE, CLASH, DECISIVE, UNDERTAKE, WAYPOINT, FINISH, CONNECT, DEVELOP,
            HEAL, HEARTEN, RESUPPLY, ADVANCE, BOND)
_EXPERIMENTAL = {f"{WEAPON_MASTER}/abilities/0": ENTER, f"{SCAVENGER}/abilities/0": RESUPPLY}
_PASSIVE = {f"{EXPLORER}/abilities/0": (WAYPOINT, FINISH)}
_REWARDS = dict(zip(Rank, (1, 2, 4, 8, 12), strict=True))


def _alpha(state, **updates):
    return state.model_copy(update={"alpha": state.alpha.model_copy(update=updates)})


def _character(state, **updates):
    return state.model_copy(update={"character": state.character.model_copy(update=updates)})


def _gain(state, value):
    return _character(state, momentum=state.character.momentum.gain(value).momentum)


def _target(state, identity, kind=None):
    target = state.world.get(identity)
    if (target is None or target.hidden or not accessible(state.world, target)
        or kind and target.kind != kind):
        raise TurnRejected("This move requires an established and accessible target")
    return target


def _pending(state, name):
    record = getattr(state.alpha, name)
    if record is None or record.status != "active":
        raise TurnRejected(f"There is no active {name} to resolve")
    return record


def _owned(state, ability):
    return any(ability in asset.enabled_abilities for asset in state.character.assets)


def _ground(state, proposal):
    if not proposal.grounds:
        raise TurnRejected("This ruling needs concrete evidence from an established entity")
    for ground in proposal.grounds:
        target = _target(state, ground.entity_id)
        if not any(prop.key == ground.property_key and prop.public and prop.value == ground.expected
                   for prop in target.properties):
            raise TurnRejected("The proposed ruling contradicts the established visible facts")


def _finished(state, cp, **changes):
    checkpoint = cp.model_copy(update={"choices": (), "unresolved": None, **changes})
    return _alpha(state, latest=checkpoint)


def _await(state, cp, *choices, issue=None):
    return _alpha(state, latest=cp.model_copy(update={"choices": choices, "unresolved": issue}))


def _travel(state, cp):
    travel_id = cp.proposal.target_id
    route = _target(state, travel_id)
    if not route.connects or state.world.location_id not in route.connects:
        raise TurnRejected("Select a connected expedition waypoint")
    destination = next(place for place in route.connects if place != state.world.location_id)
    world = travel(state.world, Travel(kind="travel", access_id=travel_id, destination_id=destination), cp.action_id)
    expedition = state.alpha.expedition
    if destination not in expedition.evidence:
        expedition = expedition.model_copy(update={"track": expedition.track.mark().track,
                                                   "evidence": (*expedition.evidence, destination)})
    return _alpha(state.model_copy(update={"world": evidence(world, cp.action_id)}), expedition=expedition)


def _recover(state, move_id):
    meter, impact, amount, reduced = {
        HEAL: (Meter.HEALTH, Impact.WOUNDED, 3, 2),
        HEARTEN: (Meter.SPIRIT, Impact.SHAKEN, 2, 1),
        RESUPPLY: (Meter.SUPPLY, Impact.UNPREPARED, 2, 1),
    }[move_id]
    condition = state.character.conditions
    marked = condition.has_impact(impact)
    if marked:
        condition = condition.clear(impact, authorized=True)
    condition = condition.gain(meter, reduced if marked else amount).state
    return _character(state, conditions=condition, momentum=state.character.momentum.with_applicable_impacts(
        len(condition.impacts)))


def _effect(state, cp):
    mid = cp.proposal.move_id
    hit = cp.accepted.outcome
    strong = hit == "strong_hit"
    weak = hit == "weak_hit"
    if cp.proposal.ability_id in _EXPERIMENTAL and (strong or weak):
        state = _gain(state, 1)
        if cp.proposal.ability_id.startswith(SCAVENGER) and strong and cp.accepted.roll.original.match:
            return _await(state, cp, issue="The Scavenger discovery needs a unique finding before its reward.")
    if mid == ENTER:
        if strong:
            return _finished(_alpha(_gain(state, 2), in_control=True), cp)
        if weak:
            return _await(state, cp, "take_momentum", "take_control")
        return _finished(_alpha(state, in_control=False), cp)
    if mid in (STRIKE, CLASH):
        track = state.alpha.combat
        marks = 2 if strong or (weak and mid == STRIKE) else 1 if weak else 0
        combat = track.model_copy(update={"track": track.track.mark(marks).track})
        state = _alpha(state, combat=combat, in_control=strong)
        if hit == "miss" or (weak and mid == CLASH):
            return _await(state, cp, issue="Pay the Price requires a grounded setback.")
        if weak:
            return _await(state, cp, issue="Your attack exposes you to a grounded danger.")
        return _finished(state, cp)
    if mid == UNDERTAKE:
        if strong:
            return _finished(_travel(state, cp), cp)
        if weak:
            return _await(state, cp, "suffer_travel_cost", "face_waypoint_peril")
        return _await(state, cp, issue="The expedition is waylaid. Pay the Price.")
    if mid == WAYPOINT:
        if _owned(state, f"{EXPLORER}/abilities/0") and (strong or weak):
            state = _gain(state, 1)
            cp = cp.model_copy(update={"applied_abilities": (f"{EXPLORER}/abilities/0",)})
        if strong:
            return _await(state, cp, "find_opportunity", "mark_expedition")
        return _await(_gain(state, 1) if weak else state, cp,
                      issue="Establish an ominous discovery." if weak else "Pay the Price for the waypoint peril.")
    if mid == CONNECT:
        if not strong:
            return _await(state, cp, issue="Establish their complication or cost." if weak else "Pay the Price.")
        return _connection(state, cp)
    if mid in (HEAL, HEARTEN, RESUPPLY):
        if hit == "miss":
            return _await(state, cp, issue="Recovery failed. Pay the Price.")
        if mid == RESUPPLY and weak:
            return _await(state, cp, issue="Resolve the resupply obstacle before taking supplies.")
        if mid == RESUPPLY:
            return _await(state, cp, "restore_supply")
        state = _recover(state, mid)
        if weak and mid == HEAL:
            return _await(state, cp, "lose_momentum", "sacrifice_resources")
        if weak:
            return _await(state, cp, issue="Establish the interruption before losing 1 momentum.")
        return _finished(state, cp)
    raise TurnRejected("This move has no composed outcome")


def _connection(state, cp):
    proposal = cp.proposal
    track = AlphaTrack(target_id=proposal.target_id, title=proposal.objective, track=ProgressTrack(Rank(proposal.rank)))
    return _finished(_alpha(state, connections=(*state.alpha.connections, track)), cp)


def _continuation(state, request, engine):
    cp = state.alpha.latest
    if cp is None or request.move_id != cp.proposal.move_id:
        raise TurnRejected("Finish the recorded move before attempting another")
    choice = request.choice
    if cp.unresolved:
        if ((cp.progress_roll and not (cp.proposal.move_id == FINISH and cp.outcome == "weak_hit"))
            or cp.unresolved.startswith("The Scavenger discovery")):
            raise TurnRejected(cp.unresolved)
        plan = request.setback
        if choice != "resolve_setback" or plan is None or not all(
            isinstance(step, ChangeProperty) and
            ((step.property_key in {"open", "powered", "shielded", "stabilized"} and step.value is False)
             or (step.property_key == "damaged" and step.value is True)) for step in plan.steps
        ):
            raise TurnRejected(f"Unresolved: {cp.unresolved} A compatible world setback must be grounded in the scene.")
        for step in plan.steps:
            target = _target(state, step.target_id)
            if target.holder != state.world.character_id and not target.connects and target.entity_id != cp.proposal.target_id:
                raise TurnRejected("A setback cannot damage an unrelated entity")
        world = apply_plan(state.world, plan, cp.action_id, outcome="miss")
        state = state.model_copy(update={"world": world})
        if cp.proposal.move_id == UNDERTAKE and cp.accepted.outcome == "weak_hit":
            state = _travel(state, cp)
        if cp.proposal.move_id == CONNECT and cp.accepted.outcome == "weak_hit":
            return _connection(state, cp)
        if cp.proposal.move_id == RESUPPLY and cp.accepted.outcome == "weak_hit":
            return _await(state, cp, "restore_supply")
        if cp.proposal.move_id == HEARTEN and cp.accepted.outcome == "weak_hit":
            state = _character(state, momentum=state.character.momentum.lose(1).momentum)
        if cp.proposal.move_id == FINISH:
            return _finish_expedition(state, cp, reduced=True)
        return _finished(state, cp)
    if choice not in cp.choices:
        raise TurnRejected("Choose an available continuation for the recorded move")
    if choice in {"burn", "do_not_burn"}:
        accepted = finalize_momentum_roll(cp.roll, burn=choice == "burn")
        return _effect(_character(state, momentum=accepted.momentum),
                       cp.model_copy(update={"accepted": accepted, "outcome": accepted.outcome}))
    if choice == "face_waypoint_peril":
        return _await(state, cp, issue="Establish a peril at the waypoint before marking progress.")
    if choice in {"suffer_travel_cost", "suffer_decisive_cost"}:
        return _await(state, cp, "cost_momentum", "cost_supply")
    if choice in {"cost_momentum", "cost_supply"}:
        if choice == "cost_momentum":
            state = _character(state, momentum=state.character.momentum.lose(2).momentum)
        else:
            state = _supply_cost(state)
        if request.move_id == UNDERTAKE:
            state = _travel(state, cp)
        else:
            combat = state.alpha.combat.model_copy(update={"status": "completed"})
            state = _alpha(state, combat=combat, in_control=False)
            state = state.model_copy(update={"world": evidence(state.world, cp.action_id)})
        return _finished(state, cp)
    if choice == "take_momentum":
        state = _gain(state, 2)
    elif choice == "take_control":
        state = _alpha(state, in_control=True)
    elif choice == "restore_supply":
        state = _recover(state, RESUPPLY)
    elif choice == "find_opportunity":
        state = _gain(state, 2)
    elif choice == "mark_expedition":
        expedition = state.alpha.expedition
        site = state.world.location_id
        marker = f"{site}/survey"
        if marker in expedition.evidence:
            raise TurnRejected("This waypoint was already surveyed for this expedition")
        state = _alpha(state, expedition=expedition.model_copy(update={"track": expedition.track.mark().track,
                    "evidence": (*expedition.evidence, marker)}))
    elif choice == "lose_momentum":
        state = _character(state, momentum=state.character.momentum.lose(2).momentum)
    elif choice == "sacrifice_resources":
        state = _supply_cost(state)
    elif choice == "find_inspiration":
        state = _gain(state, 1)
        state = _alpha(state, inspirations=(*state.alpha.inspirations, cp.proposal.target_id))
    elif choice in {"bolster_influence", "expand_influence"}:
        connection = next(item for item in state.alpha.connections if item.target_id == cp.proposal.target_id)
        if choice == "expand_influence" and not cp.proposal.objective:
            raise TurnRejected("The expanded bond needs a proposed second role")
        record = connection.model_copy(update={"status": "completed", "bond_choice": choice,
                                                "second_role": cp.proposal.objective if choice == "expand_influence" else None})
        state = _alpha(state, connections=tuple(record if item is connection else item for item in state.alpha.connections),
                       bonds_ticks=state.alpha.bonds_ticks + _REWARDS[connection.track.rank])
    elif choice == "confirm_advance":
        state = _purchase(state, cp.proposal, engine._reference)
    return _finished(state, cp)


def _supply_cost(state):
    condition = state.character.conditions
    if condition.supply < 2:
        raise TurnRejected("Insufficient supply for this option. Choose Lose Momentum.")
    after = condition.sacrifice_resources(2, authorized=True).state
    return _character(state, conditions=after, momentum=state.character.momentum.with_applicable_impacts(
        len(after.impacts)))


def _finish_expedition(state, cp, *, reduced=False):
    record = state.alpha.expedition
    index = list(Rank).index(record.track.rank)
    reward = (_REWARDS[list(Rank)[index - 1]] if index else 0) if reduced else _REWARDS[record.track.rank]
    explorer = f"{EXPLORER}/abilities/0"
    if _owned(state, explorer):
        reward += 1
        cp = cp.model_copy(update={"applied_abilities": (explorer,)})
    state = _alpha(state, expedition=record.model_copy(update={"status": "completed"}),
                   discoveries_ticks=state.alpha.discoveries_ticks + reward)
    return _finished(state.model_copy(update={"world": evidence(state.world, cp.action_id)}), cp)


def _purchase(state, proposal, reference):
    asset_id = proposal.target_id
    if asset_id not in PLAYABLE_ASSETS:
        raise TurnRejected("Only supported starting paths are available to acquire or upgrade")
    existing = next((item for item in state.character.assets if item.asset_id == asset_id), None)
    cost = 2 if existing else 3
    remaining = (state.quests_legacy.experience + QuestsLegacy(total_ticks=state.alpha.discoveries_ticks).experience
                 + QuestsLegacy(total_ticks=state.alpha.bonds_ticks).experience)
    if remaining - state.alpha.spent_experience < cost:
        raise TurnRejected("There is insufficient earned experience")
    if existing:
        # Explorer's second ability has a supported inspiration branch. Other upgrades remain unavailable.
        ability = f"{EXPLORER}/abilities/1"
        if asset_id != EXPLORER or proposal.ability_id != ability or ability in existing.enabled_abilities:
            raise TurnRejected("That upgrade has no executable alpha branch")
        new = existing.model_copy(update={"enabled_abilities": (*existing.enabled_abilities, ability)})
    else:
        _ground(state, proposal)
        if proposal.ability_id:
            raise TurnRejected("New assets begin with the published enabled abilities")
        new = owned(reference, asset_id)
    assets = (*tuple(item for item in state.character.assets if item.asset_id != asset_id), new)
    return _alpha(_character(state, assets=assets), spent_experience=state.alpha.spent_experience + cost)


def resolve_alpha(state, action_id, proposal, engine):
    if state.alpha is None or engine._reference is None:
        raise TurnRejected("This move needs an open campaign and the pinned reference")
    if state.alpha.latest and (state.alpha.latest.choices or state.alpha.latest.unresolved):
        return _continuation(state, proposal, engine)
    if proposal.choice or proposal.setback:
        raise TurnRejected("There is no matching move continuation")
    mid = proposal.move_id
    if mid == INSPIRATION:
        _ground(state, proposal)
        target = _target(state, proposal.target_id)
        if (not _owned(state, INSPIRATION) or target.entity_id in state.alpha.inspirations
            or not any(ground.entity_id == target.entity_id and ground.property_key == "wondrous"
                       and ground.expected is True for ground in proposal.grounds)):
            raise TurnRejected("The Explorer upgrade needs a new established wondrous sight")
        return _await(state, AlphaCheckpoint(action_id=action_id, proposal=proposal, experimental=True),
                      "find_inspiration")
    if mid not in COMPOSED:
        raise TurnRejected("This imported move currently has no executable open-campaign branch")
    engine._reference.get(mid, expected_type="move")
    cp = AlphaCheckpoint(action_id=action_id, proposal=proposal, experimental=bool(proposal.ability_id and mid != ADVANCE))
    if mid == ADVANCE:
        _purchase(state, proposal, engine._reference)
        return _await(state, cp, "confirm_advance")
    if mid in (FINISH, DECISIVE):
        family = "expedition" if mid == FINISH else "combat"
        record = _pending(state, family)
        if not record.track.ticks:
            raise TurnRejected("Establish progress toward this objective first")
        result = roll_progress(record.track, dice_source=engine._dice_source)
        outcome = result.outcome
        if mid == DECISIVE and not state.alpha.in_control:
            if outcome == "weak_hit":
                outcome = "miss"
            elif outcome == "strong_hit" and not result.match:
                outcome = "weak_hit"
        cp = cp.model_copy(update={"progress_roll": result, "outcome": outcome})
        if outcome == "strong_hit":
            if mid == FINISH:
                return _finish_expedition(state, cp)
            state = _alpha(state, combat=record.model_copy(update={"status": "completed"}))
            state = state.model_copy(update={"world": evidence(state.world, cp.action_id)})
            return _finished(_gain(state, 1), cp)
        if outcome == "weak_hit":
            if mid == FINISH:
                return _await(state, cp, issue="Establish the unforeseen expedition complication before the reduced reward.")
            return _await(_alpha(state, in_control=False), cp, "suffer_decisive_cost")
        if mid == DECISIVE and outcome == "miss":
            state = _alpha(state, combat=record.model_copy(update={"status": "failed"}), in_control=False)
        return _await(state, cp, issue="This progress outcome requires a continuation outside the supported branches.")
    if mid in (DEVELOP, BOND):
        npc = _target(state, proposal.target_id, "npc")
        record = next((item for item in state.alpha.connections if item.target_id == npc.entity_id), None)
        if record is None or record.status != "active":
            raise TurnRejected("This action needs an established unbonded connection")
        if mid == BOND:
            if not record.track.ticks:
                raise TurnRejected("Develop the relationship before attempting a bond")
            result = roll_progress(record.track, dice_source=engine._dice_source)
            cp = cp.model_copy(update={"progress_roll": result, "outcome": result.outcome})
            if result.outcome == "strong_hit":
                return _await(state, cp, "bolster_influence", *("expand_influence",) if proposal.objective else ())
            return _await(state, cp, issue="The bond requires an unresolved request or relationship setback.")
        proof = proposal.objective
        receipt = engine._store.receipt(proof) if proof in state.world.evidence else None
        occurred = getattr(receipt.operation, "proposal", None) if receipt else None
        if (proof in record.evidence or not isinstance(occurred, WorldPlan) or not any(
            isinstance(step, Transfer) and step.from_holder == state.world.character_id and step.to_holder == npc.entity_id
            for step in occurred.steps
        )):
            raise TurnRejected("This relationship branch needs a distinct gift committed to the connection")
        updated = record.model_copy(update={"track": record.track.mark().track, "evidence": (*record.evidence, proof)})
        return _finished(_alpha(state, connections=tuple(updated if item is record else item
                                                        for item in state.alpha.connections)), cp)
    if mid in (ENTER, CONNECT):
        target = _target(state, proposal.target_id, "npc")
        if not proposal.rank or not proposal.objective:
            raise TurnRejected("Establish an objective or connection role and a rank")
        if mid == CONNECT and any(item.target_id == target.entity_id for item in state.alpha.connections):
            raise TurnRejected("You already have this connection. Develop the relationship instead.")
        if mid == ENTER:
            current = state.alpha.combat
            if current and current.status == "active":
                raise TurnRejected("Resolve the current fight first")
            state = _alpha(state, combat=AlphaTrack(target_id=target.entity_id, title=proposal.objective,
                           track=ProgressTrack(Rank(proposal.rank))), in_control=False)
    if mid in (STRIKE, CLASH):
        record = _pending(state, "combat")
        _target(state, record.target_id, "npc")
        if state.alpha.in_control != (mid == STRIKE):
            raise TurnRejected("Use Strike in control or Clash in a bad spot")
    if mid == UNDERTAKE:
        route = _target(state, proposal.target_id)
        if not route.connects or route.value("open") is not True:
            raise TurnRejected("An expedition segment needs a known open route")
        current = state.alpha.expedition
        if current is None or current.status != "active":
            if not proposal.rank or not proposal.objective:
                raise TurnRejected("Name and rank the new expedition")
            current = AlphaTrack(target_id=route.entity_id, title=proposal.objective,
                                 track=ProgressTrack(Rank(proposal.rank)), evidence=(state.world.location_id,))
            state = _alpha(state, expedition=current)
    if mid == WAYPOINT:
        expedition = _pending(state, "expedition")
        if state.world.location_id not in expedition.evidence:
            raise TurnRejected("Explore a waypoint actually reached on this expedition")
    if mid in (HEAL, HEARTEN, RESUPPLY):
        _ground(state, proposal)
    approach = proposal.approach
    if mid in (STRIKE, CLASH) and approach not in {"edge", "iron"}:
        raise TurnRejected("Attacks use edge at range or iron at close quarters")
    if mid == UNDERTAKE and approach not in {"edge", "shadow", "wits"}:
        raise TurnRejected("Expedition segments use speed, stealth or vigilance")
    if mid == RESUPPLY and approach not in {"heart", "iron", "shadow", "wits"}:
        raise TurnRejected("Select a supported resupply approach")
    if mid in (HEARTEN, CONNECT):
        base = state.character.heart
    elif mid == WAYPOINT:
        base = state.character.wits
    elif mid == HEAL:
        base = min(state.character.iron, state.character.wits)  # Self-treatment branch.
    elif approach:
        base = getattr(state.character, approach)
    else:
        raise TurnRejected("This move needs a supported approach")
    add = 0
    if proposal.ability_id:
        if _EXPERIMENTAL.get(proposal.ability_id) != mid or not _owned(state, proposal.ability_id):
            raise TurnRejected("The requested ability is unowned or has no applicable executable branch")
        engine._reference.get(proposal.ability_id)
        _ground(state, proposal)
        wanted = ("personal_combat", True) if mid == ENTER else ("abandoned", True)
        if (mid == ENTER and not any(ground.entity_id == proposal.target_id and
                                    (ground.property_key, ground.expected) == wanted for ground in proposal.grounds)
            or mid == RESUPPLY and (approach != "wits" or not any(
                ground.entity_id == state.world.location_id and (ground.property_key, ground.expected) == wanted
                for ground in proposal.grounds))):
            raise TurnRejected("The established fiction does not support that ability trigger")
        add = 1
        cp = cp.model_copy(update={"applied_abilities": (proposal.ability_id,)})
    state, rolled = ordinary_roll(state, base, engine._dice_source, ability_add=add)
    cp = cp.model_copy(update={"roll": rolled})
    if rolled.burn_preview:
        return _await(state, cp, "burn", "do_not_burn")
    accepted = finalize_momentum_roll(rolled, burn=False)
    return _effect(state, cp.model_copy(update={"accepted": accepted, "outcome": accepted.outcome}))
