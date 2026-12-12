import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from starforged.campaign_store import CampaignStore, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.conditions import Conditions, Impact
from starforged.rules.momentum import Momentum
from starforged.rules.progress import Rank
from starforged.rules.suffer_table import ENDURE_HARM
from starforged.turn import (
    GATHER_INFORMATION, GEAR_ITEM, HEAL, CheckGear, ChooseAdventure, ChooseBurn, ChooseQuest,
    Compel, ContinueCost, CostOption, FaceDanger, FaceThreshold, FulfillVow, Investigate, Observe,
    QuestInteraction, ReachMilestone, Recover, ResolveConsequence, SecureAdvantage, StartAction, SwearVow, research_fixture,
)
from test_endure import Dice, consequence, decide
from test_quests import prepared


class Scene:
    def __init__(self, tmp_path, *dice, current=2, supply=3, conditions=None, vows=(), threshold_context=None, tech=False):
        self.store = CampaignStore(tmp_path / "adventure.sqlite")
        self.dice = Dice(*dice)
        state = research_fixture("campaign", "character", with_access=True, with_recovery=True,
                                 with_adventure=True, threshold_context=threshold_context, with_tech=tech)
        conditions = conditions or Conditions(supply=supply)
        character = state.character.model_copy(update={"conditions": conditions,
            "momentum": Momentum(current, len(conditions.impacts)), "edge": 4, "shadow": 3})
        self.store.initialize(state.model_copy(update={
            "character": character, "vows": vows, "active_track": None if vows else state.active_track,
        }))

    @property
    def engine(self):
        return GameplayController(CampaignStore(self.store.path), dice_source=self.dice)

    def request(self, cls, **kwargs):
        view = self.engine.view()
        return cls(operation_id=f"op{view.revision}", expected_revision=view.revision,
                   action_id=view.action_id, **kwargs)

    def start(self, proposal):
        revision = self.store.load().revision
        return self.engine.submit(StartAction(operation_id=f"op{revision}", expected_revision=revision,
                                              action_id=f"action{revision}", proposal=proposal))

    def prepare(self, approach="wits", target="maintenance_console"):
        return self.start(SecureAdvantage(approach=approach, target_fact_id=target))

    def persuade(self, approach="charm"):
        return self.start(Compel(approach=approach, target_fact_id="station_keeper",
                                 request_id="staff_entrance", leverage_fact_id="crew_credit"))

    def gear(self, **kwargs):
        return self.start(CheckGear(target_fact_id="gear_pouch", item_id=GEAR_ITEM, **kwargs))

    def choose(self, choice):
        return self.engine.submit(self.request(ChooseAdventure, choice=choice))

    def setback(self, target, fact):
        return self.engine.submit(self.request(ResolveConsequence, obligation="adventure_price",
                                               target_fact_id=target, fact_ids=(fact,), price="narrative"))


@pytest.mark.parametrize(("approach", "base"), [("edge", 4), ("heart", 2), ("iron", 1), ("shadow", 3), ("wits", 3)])
def test_secure_approaches_and_strong_rewards(tmp_path, approach, base):
    q = Scene(tmp_path, 6, 1, 1)
    view = q.prepare(approach)
    assert view.investigation.roll.original.base_value == base
    assert view.investigation.roll.match and view.momentum == 4
    assert view.next_roll_add == view.investigation.adventure.earned_add
    assert view.adventure_site.preparation == "secured"
    assert q.engine.view() == view
    with pytest.raises(TurnRejected, match="already resolved"):
        q.prepare(approach)
    assert q.dice.calls == [6, 10, 10]


@pytest.mark.parametrize("choice", ["momentum", "next_roll_add"])
def test_secure_weak_awards_only_the_chosen_benefit(tmp_path, choice):
    q = Scene(tmp_path, 3, 1, 10)
    pending = q.prepare()
    assert pending.adventure_site.preparation == "secured" and pending.next_roll_add is None
    op = q.request(ChooseAdventure, choice=choice)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda _: q.engine.submit(op), range(2))
    assert a == b and a.momentum == (4 if choice == "momentum" else 2)
    assert bool(a.next_roll_add) == (choice == "next_roll_add")


@pytest.mark.parametrize(("method", "target", "setback", "field", "expected"), [
    ("prepare", "maintenance_console", "console_setback", "preparation", "failed"),
    ("persuade", "station_keeper", "keeper_refusal", "keeper", "refused"),
    ("gear", "gear_pouch", "cable_absence", "item", "absent"),
])
def test_misses_commit_explicit_context_without_reward(tmp_path, method, target, setback, field, expected):
    q = Scene(tmp_path, 1, 8, 8)
    pending = getattr(q, method)()
    assert pending.investigation.required_fate_move.endswith("/pay_the_price")
    assert pending.facts == () and q.engine.view() == pending
    view = q.setback(target, setback)
    assert getattr(view.adventure_site, field) == expected
    assert view.next_roll_add is None and view.momentum == 2 and not view.owned_items
    assert view.facts[0].fact_id == setback
    with pytest.raises(TurnRejected):
        getattr(q, method)()
    assert q.dice.calls == [6, 10, 10]


def test_new_preparation_replaces_consumed_entitlement(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 6, 1, 1, 6, 1, 1)
    first = q.prepare()
    second = q.prepare(target="relay_panel")
    assert second.investigation.roll.add_source == first.next_roll_add
    assert second.investigation.roll.add_used_revision == second.revision
    assert second.next_roll_add != first.next_roll_add
    gear = q.gear()
    assert gear.investigation.roll.add_source == second.next_roll_add and gear.next_roll_add is None


@pytest.mark.parametrize(("approach", "base"), [
    ("charm", 2), ("pacify", 2), ("encourage", 2), ("threaten", 1), ("lie", 3), ("swindle", 3),
])
def test_compel_approaches_and_observable_commitment(tmp_path, approach, base):
    q = Scene(tmp_path, 6, 1, 2)
    view = q.persuade(approach)
    assert view.investigation.roll.original.base_value == base
    assert view.adventure_site.keeper == "authorized" and view.momentum == 3
    assert "usable key" in view.investigation.adventure.effect


@pytest.mark.parametrize("decision", ["accept", "decline"])
def test_compel_weak_barter_transfers_only_after_consent(tmp_path, decision):
    q = Scene(tmp_path, 6, 1, 2, 4, 1, 10)
    q.gear()
    offered = q.persuade("barter")
    assert offered.adventure_site.keeper == "unasked" and offered.owned_items == (GEAR_ITEM,)
    assert offered.investigation.adventure.counteroffer.condition == "transfer_cable" and offered.momentum == 4
    op = q.request(ChooseAdventure, choice=decision)
    view = q.engine.submit(op)
    assert q.engine.submit(op) == view and view.momentum == 4
    assert view.adventure_site.keeper == ("authorized" if decision == "accept" else "declined")
    assert view.owned_items == (() if decision == "accept" else (GEAR_ITEM,))
    assert view.adventure_site.item == ("with_keeper" if decision == "accept" else "owned")


@pytest.mark.parametrize(("approach", "keeper"), [("charm", "authorized"), ("threaten", "condition_pending")])
def test_compel_other_counteroffers(tmp_path, approach, keeper):
    q = Scene(tmp_path, 4, 1, 10)
    offered = q.persuade(approach)
    assert offered.investigation.adventure.counteroffer.terms
    view = q.choose("accept")
    assert view.adventure_site.keeper == keeper
    if keeper == "condition_pending":
        assert view.stage == "unsupported" and "conduit" in view.investigation.unsupported_reason


@pytest.mark.parametrize(("choice", "supply", "momentum"), [
    ("sacrifice_resources", 2, 2), ("lose_momentum", 3, 0),
])
def test_weak_gear_owns_item_before_required_cost(tmp_path, choice, supply, momentum):
    q = Scene(tmp_path, 4, 1, 10)
    first = q.gear()
    assert first.owned_items == (GEAR_ITEM,) and first.stage == "awaiting_adventure"
    with pytest.raises(TurnRejected, match="pending action"):
        q.start(Observe(fact_ids=("terminal",)))
    view = q.choose(choice)
    assert view.stage == "completed" and view.owned_items == (GEAR_ITEM,)
    assert (view.supply, view.momentum) == (supply, momentum)
    assert view.investigation.adventure.roll_time_supply == first.investigation.roll.original.base_value == 3
    assert q.engine.view() == view


@pytest.mark.parametrize("unprepared", [False, True])
def test_zero_supply_gear_cost_stays_unresolved_with_owned_item(tmp_path, unprepared):
    conditions = Conditions(supply=0)
    if unprepared:
        conditions = conditions.mark(Impact.UNPREPARED, authorized=True)
    q = Scene(tmp_path, 4, 1, 10, conditions=conditions)
    first = q.gear()
    assert first.investigation.roll.original.base_value == 0
    pending = q.choose("sacrifice_resources")
    assert pending.stage == "unsupported" and pending.owned_items == (GEAR_ITEM,)
    assert pending.investigation.outstanding_cost.remainder == 1
    assert q.store.load().pending.adventure.roll_time_supply == 0


def test_gear_momentum_remainder_uses_existing_track_route(tmp_path):
    q = Scene(tmp_path, 4, 1, 10, current=-6)
    q.gear(progress_track_id="research_vow")
    pending = q.choose("lose_momentum")
    option = CostOption(kind="progress", target_id="research_vow")
    op = q.request(ContinueCost, step_id=pending.investigation.outstanding_cost.step_id, option=option)
    view = q.engine.submit(op)
    assert view.stage == "completed" and view.active_track.track.ticks == 4
    assert view.owned_items == (GEAR_ITEM,) and q.engine.submit(op) == view


def test_integrated_preparation_observation_compel_and_investigation(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 4, 1, 6, 6, 1, 1)
    source = q.prepare().next_roll_add
    assert q.start(Observe(fact_ids=("station_keeper",))).next_roll_add == source
    assert "console_setback" not in q.engine.view().model_dump_json()
    compelled = q.persuade()
    assert compelled.investigation.roll.add_source == source and compelled.next_roll_add is None
    assert compelled.investigation.final.outcome == "strong_hit"
    investigation = q.start(Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"))
    assert investigation.investigation.roll.original.adds == 0
    view = q.engine.submit(q.request(ResolveConsequence, fact_ids=("archive_index",)))
    assert view.adventure_site.keeper == "authorized" and view.facts[0].fact_id == "archive_index"


@pytest.mark.parametrize("move", ["heal", "oath", "threshold", "face_danger", "gather"])
def test_entitlement_applied_at_other_ordinary_roll_entrypoints(tmp_path, move):
    q = Scene(tmp_path, 6, 1, 1, 4, 2, 10, threshold_context="desolation_crisis")
    source = q.prepare().next_roll_add
    proposal = {
        "heal": Recover(move_id=HEAL, approach="self_treat", target_fact_id="aid_station"),
        "oath": SwearVow(vow_id="research_vow", rank=Rank.DANGEROUS),
        "threshold": FaceThreshold(context="desolation_crisis"),
        "face_danger": FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"),
        "gather": Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"),
    }[move]
    view = q.start(proposal)
    roll = view.investigation.roll if view.investigation else view.threshold.roll if view.threshold else view.quest.oath
    assert roll.add_source == source and roll.original.adds == 1 and view.next_roll_add is None


def test_progress_roll_preserves_add_for_nested_oath(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 1, 10, 3, 2, 10, vows=(prepared(Rank.DANGEROUS, 16),))
    source = q.prepare().next_roll_add
    fulfilled = q.start(FulfillVow(vow_id="research_vow"))
    assert fulfilled.quest.progress_roll.challenge_dice == (1, 10) and fulfilled.next_roll_add == source
    view = q.engine.submit(q.request(ChooseQuest, choice="swear_follow_up"))
    assert view.quest.follow_up_oath.add_source == source and view.next_roll_add is None
    assert view.quest.progress_roll == fulfilled.quest.progress_roll


def test_nested_resistance_uses_shared_roll_entry_with_authorized_add(tmp_path):
    # An ordinary parent normally spends the add first. Exercise the nested
    # entry directly with a still-unspent source and a committed resistance choice.
    q = Scene(tmp_path, 6, 1, 1, 4, 3, 10, 3, 1, 10)
    source = q.prepare().next_roll_add
    parent = q.start(FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"))
    paid = q.engine.submit(consequence(parent, ENDURE_HARM))
    assert paid.investigation.suffer.stage == "resistance"
    snapshot = q.store.load().model_copy(update={"next_roll_add": source})
    state, view = q.engine._apply(snapshot, decide(paid, "resist"))
    assert view.investigation.suffer.roll.add_source == source and state.next_roll_add is None
    assert view.investigation.suffer.roll.original.base_value == 4
    assert view.investigation.roll == parent.investigation.roll


def test_burn_and_negative_momentum_preserve_original_add_provenance(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 1, 6, 6, current=7)
    source = q.prepare().next_roll_add
    pending = q.gear()
    assert pending.stage == "awaiting_burn" and pending.next_roll_add is None
    final = q.engine.submit(q.request(ChooseBurn, burn=True))
    assert final.investigation.final.burned and final.investigation.roll.add_source == source
    assert final.momentum == 3
    folder = tmp_path / "negative"
    folder.mkdir()
    negative = Scene(folder, 2, 1, 1, 2, 1, 1, current=-4)
    first = negative.prepare()
    assert first.momentum == -2
    gear = negative.gear()
    assert gear.investigation.roll.action_die_cancelled and gear.investigation.roll.original.action_die == 2
    assert gear.investigation.roll.action_score == 4


def test_invalid_proposals_stale_operations_and_rollback_leave_add_intact(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 6, 1, 1)
    source = q.prepare().next_roll_add
    for proposal in (
        SecureAdvantage(approach="edge", target_fact_id="service_hatch"),
        CheckGear(target_fact_id="gear_pouch", item_id="vague_tool"),
        Compel(approach="barter", target_fact_id="station_keeper", request_id="staff_entrance",
               leverage_fact_id="crew_credit"),
        Compel(approach="threaten", target_fact_id="station_keeper", request_id="impossible",
               leverage_fact_id="crew_credit"),
    ):
        with pytest.raises(TurnRejected):
            q.start(proposal)
    with pytest.raises(ValidationError):
        CheckGear(target_fact_id="gear_pouch", item_id=GEAR_ITEM, adds=1)
    with pytest.raises(StaleRevision):
        q.engine.submit(StartAction(action_id="stale", operation_id="stale", expected_revision=0,
                                    proposal=CheckGear(target_fact_id="gear_pouch", item_id=GEAR_ITEM)))
    assert q.dice.calls == [6, 10, 10]
    with sqlite3.connect(q.store.path) as db:
        db.execute("CREATE TRIGGER fail BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.gear()
    state = q.store.load()
    assert state.next_roll_add == source and state.adventure_site.item == "unknown"


def test_invalid_earning_source_rejected_on_load(tmp_path):
    q = Scene(tmp_path, 6, 1, 1)
    q.prepare()
    with sqlite3.connect(q.store.path) as db:
        state = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        state["next_roll_add"]["action_id"] = "invented"
        db.execute("UPDATE campaign SET state = ?", (json.dumps(state),))
    with pytest.raises(ValueError, match="current receipt"):
        q.store.load()


def test_keeper_key_opens_actual_sealed_route_and_qualifies_for_milestone(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 6, 1, 1, 1, 9, 10, vows=(prepared(Rank.DANGEROUS, 0).model_copy(
        update={"achievements": ()}),))
    q.prepare()
    q.persuade()
    q.start(Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"))
    q.engine.submit(q.request(ResolveConsequence, fact_ids=("sealed_transfer",), price="narrative"))
    progress = q.start(ReachMilestone(vow_id="research_vow", achievement_id="keeper_key"))
    assert progress.vows[0].track.ticks == 8 and progress.hatch_access == "jammed"
    recovered = q.start(QuestInteraction(vow_id="research_vow", interaction="secure_data"))
    assert "secure_data" in recovered.vows[0].achievements


def test_adventure_miss_retains_add_use_when_nested_suffer_runs(tmp_path):
    from starforged.turn import SufferCost
    q = Scene(tmp_path, 6, 1, 1, 1, 9, 10, 6, 1, 1)
    source = q.prepare().next_roll_add
    missed = q.gear()
    assert missed.investigation.roll.add_source == source and missed.adventure_site.item == "absent"
    pending = q.engine.submit(q.request(
        ResolveConsequence, obligation="adventure_price", target_fact_id="gear_pouch",
        fact_ids=("cable_absence",), price="suffer", cost=SufferCost(move_id=ENDURE_HARM, amount=1),
    ))
    resisted = q.engine.submit(decide(pending, "resist"))
    assert resisted.investigation.suffer.roll.original.adds == 0
    assert resisted.investigation.roll == missed.investigation.roll
    assert not resisted.owned_items and resisted.next_roll_add is None


def test_action_cap_and_oracle_draw_preserve_entitlement_until_ordinary_roll(tmp_path):
    from starforged.rules.oracle import roll_percentile
    q = Scene(tmp_path, 6, 1, 1, 6, 9, 10, supply=5)
    source = q.prepare().next_roll_add
    assert roll_percentile(dice_source=Dice(10, 1)).value == 1
    assert q.store.load().next_roll_add == source
    view = q.gear()
    assert view.investigation.roll.original.adds == 1
    assert view.investigation.roll.action_score == 10
