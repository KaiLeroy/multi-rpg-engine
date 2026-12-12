import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import TurnRejected
from starforged.rules.conditions import Conditions, Impact
from starforged.rules.momentum import Momentum
from starforged.rules.progress import ProgressTrack, Rank
from starforged.rules.suffer_table import ENDURE_HARM, ENDURE_STRESS
from starforged.turn import (
    FACE_DEATH, FACE_DESOLATION, RESUPPLY, ChooseBurn, ChooseQuest, ChooseThreshold,
    FaceDanger, FaceThreshold, ForsakeVow, FulfillVow, Observe, QuestInteraction, ReachMilestone,
    StartAction, SufferCost, Vow, research_fixture,
)
from test_endure import Dice, consequence, decide, reference, reopen
from test_quests import prepared
from test_recovery import choose, resolve, start


DEATH_STEPS = "locate_relay", "isolate_fault", "obtain_relay_fuse", "restore_relay"
DESOLATION_STEPS = "locate_warning", "verify_warning", "establish_channel", "broadcast_warning"


class Fixture:
    def __init__(self, tmp_path, *dice, context=None, current=2, reference=None,
                 conditions=None, vows=(), heart=2):
        self.store = CampaignStore(tmp_path / "threshold.sqlite3")
        state = research_fixture("campaign", "crew_member", with_access=True, with_recovery=True,
                                 threshold_context=context)
        conditions = conditions or Conditions(health=1, spirit=1)
        character = state.character.model_copy(update={
            "conditions": conditions, "momentum": Momentum(current, len(conditions.impacts)), "heart": heart,
        })
        self.store.initialize(state.model_copy(update={
            "character": character, "vows": vows, "active_track": None if vows else state.active_track,
        }))
        self.dice = Dice(*dice)
        self.reference = reference

    @property
    def engine(self):
        return reopen(self.store, self.dice, reference=self.reference)

    def start(self, proposal):
        revision = self.store.load().revision
        return self.engine.submit(StartAction(operation_id=f"op{revision}", expected_revision=revision,
                                              action_id=f"action{revision}", proposal=proposal))

    def request(self, cls, **values):
        view = self.engine.view()
        return cls(operation_id=f"op{view.revision}", expected_revision=view.revision,
                   action_id=view.action_id, **values)

    def choose(self, choice, **values):
        return self.engine.submit(self.request(ChooseThreshold, choice=choice, **values))

    def quest_choice(self, choice):
        return self.engine.submit(self.request(ChooseQuest, choice=choice))

    def direct(self, context):
        return self.start(FaceThreshold(context=context))

    def table(self, move, *, resupply=False):
        if resupply:
            view = self.engine.submit(start(RESUPPLY, "scavenge", needed_item_id="oxygen_regulator"))
            view = self.engine.submit(choose(view, "item"))
            view = self.engine.submit(resolve(
                view, "locker_interlock", price="suffer", cost=SufferCost(move_id=move, amount=1),
            ))
        else:
            view = self.start(FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"))
            view = self.engine.submit(consequence(view, move))
        view = self.engine.submit(decide(view, "lose_momentum"))
        return self.engine.submit(decide(view, "roll_table"))

    def attain_goal(self, vow_id, steps):
        for achievement in steps:
            self.start(QuestInteraction(vow_id=vow_id, interaction=achievement))
            self.start(ReachMilestone(vow_id=vow_id, achievement_id=achievement))


def test_certain_death_and_terminal_gating_replay(tmp_path):
    q = Fixture(tmp_path, context="fatal_collapse")
    view = q.direct("fatal_collapse")
    assert view.stage == "terminal" and view.character_status == "dead"
    assert view.ending.reason == "unavoidable" and view.threshold.roll is None
    assert q.engine.view() == view
    assert q.engine.submit(q.store.history()[0].operation) == view
    with pytest.raises(TurnRejected, match="story has ended"):
        q.start(Observe(fact_ids=("terminal",)))
    assert q.dice.calls == []


@pytest.mark.parametrize(("context", "move", "ending"), [
    ("survivable_collapse", FACE_DEATH, "dead"), ("desolation_crisis", FACE_DESOLATION, "lost"),
])
@pytest.mark.parametrize(("dice", "outcome"), [
    ((6, 2, 2), "strong_hit"), ((1, 2, 8), "weak_hit"), ((1, 8, 8), "miss"),
])
def test_direct_thresholds_all_outcomes_no_free_recovery(tmp_path, context, move, ending, dice, outcome):
    q = Fixture(tmp_path, *dice, context=context, heart=3)
    view = q.direct(context)
    assert view.threshold.move_id == move
    assert view.threshold.final.outcome == outcome
    assert view.threshold.roll.original.base_value == 3
    assert view.threshold.roll.match == (dice[1] == dice[2])
    assert (view.health, view.spirit, view.momentum, view.impacts) == (1, 1, 2, ())
    assert view.quests_legacy.total_ticks == 0
    if outcome == "weak_hit":
        assert q.engine.view() == view and view.threshold.choices == ("sacrifice", "swear")
        assert view.threshold.vision
        view = q.choose("sacrifice")
        assert view.ending.reason == "sacrifice" and view.character_status == ending
    elif outcome == "miss":
        assert view.ending.reason == "miss" and view.character_status == ending
    else:
        assert view.character_status == "active" and q.store.load().threshold_pending is None
    assert q.dice.calls == [6, 10, 10]


@pytest.mark.parametrize("burn", [True, False])
def test_threshold_burn_reopens_without_reroll(tmp_path, burn):
    q = Fixture(tmp_path, 1, 4, 4, context="survivable_collapse", current=7)
    view = q.direct("survivable_collapse")
    assert view.threshold.legal_burn_choices == (True, False)
    op = q.request(ChooseBurn, burn=burn)
    final = q.engine.submit(op)
    assert q.engine.submit(op) == final
    assert final.threshold.final.burned == burn and final.threshold.roll == view.threshold.roll
    assert final.momentum == (2 if burn else 7)
    assert final.character_status == ("active" if burn else "dead")


def test_negative_momentum_and_invalid_context(tmp_path):
    q = Fixture(tmp_path, 2, 2, 4, context="desolation_crisis", current=-2)
    with pytest.raises(TurnRejected, match="established fixture"):
        q.direct("survivable_collapse")
    assert q.dice.calls == []
    view = q.direct("desolation_crisis")
    assert view.threshold.roll.original.action_die == 2
    assert view.threshold.roll.action_die_cancelled
    assert view.character_status == "lost"


@pytest.mark.parametrize(("oath", "status", "gain"), [
    ((6, 1, 1), "active", 2), ((3, 1, 10), "active", 1), ((1, 8, 8), "entry_obstacle", 0),
])
@pytest.mark.parametrize(("context", "burden"), [
    ("survivable_collapse", Impact.DOOMED), ("desolation_crisis", Impact.TORMENTED),
])
def test_weak_threshold_actual_extreme_oath_and_burden(tmp_path, oath, status, gain, context, burden):
    q = Fixture(tmp_path, 3, 1, 9, *oath, context=context)
    original = q.direct(context)
    op = q.request(ChooseThreshold, choice="swear")
    view = q.engine.submit(op)
    assert q.engine.submit(op) == view
    vow = view.vows[0]
    assert vow.status == status and vow.track == ProgressTrack(Rank.EXTREME)
    assert view.threshold.final == original.threshold.final and view.threshold.quest.oath_result is not None
    assert view.threshold.quest.oath.original.challenge_dice == oath[1:]
    assert view.threshold.marked_burden == burden and view.threshold.linked_vow_id == vow.vow_id
    mark, = q.store.load().character.conditions.impacts
    assert (mark.impact, mark.quest_id) == (burden, vow.vow_id)
    assert (view.momentum, view.health, view.spirit) == (2 + gain, 1, 1)
    assert (q.store.load().character.momentum.maximum, q.store.load().character.momentum.reset) == (9, 1)
    assert q.dice.calls == [6, 10, 10] * 2
    if status == "entry_obstacle":
        assert q.start(QuestInteraction(vow_id=vow.vow_id, interaction="clear_threshold_entry")).vows[0].track.ticks == 0


def test_nested_oath_burn_is_independent(tmp_path):
    q = Fixture(tmp_path, 6, 1, 10, 1, 4, 5, context="survivable_collapse", current=7)
    original = q.direct("survivable_collapse")
    pending = q.choose("swear")
    assert pending.threshold.quest.stage == "oath_burn"
    assert pending.threshold.legal_burn_choices == (True, False)
    assert pending.impacts == () and pending.vows[0].status == "awaiting_oath"
    assert q.engine.view() == pending
    final = q.engine.submit(q.request(ChooseBurn, burn=True))
    assert final.threshold.final == original.threshold.final
    assert final.threshold.quest.oath_result.burned
    assert final.momentum == 4 and final.impacts == (Impact.DOOMED,)


@pytest.mark.parametrize(("move", "burden", "steps"), [
    (ENDURE_HARM, Impact.DOOMED, DEATH_STEPS),
    (ENDURE_STRESS, Impact.TORMENTED, DESOLATION_STEPS),
])
@pytest.mark.parametrize("weak", [False, True])
def test_persisted_endure_threshold_oath_and_linked_fulfillment(tmp_path, reference, move, burden, steps, weak):
    q = Fixture(tmp_path, 4, 3, 10, 1, 9, 9, 10, 1, 3, 1, 9, 6, 1, 2, 1, 9 if weak else 1,
                reference=reference)
    table = q.table(move)
    assert table.threshold.stage == "threshold_ready"
    assert table.investigation.outstanding_cost is None
    view = q.choose("roll")
    assert view.threshold.stage == "threshold_choice"
    with pytest.raises(TurnRejected, match="pending action"):
        q.start(Observe(fact_ids=("terminal",)))
    finished = q.choose("swear")
    assert finished.stage == "completed" and finished.threshold.marked_burden == burden
    assert q.engine.view() == finished
    assert finished.investigation.suffer.table == table.investigation.suffer.table
    assert finished.investigation.suffer.roll == table.investigation.suffer.roll
    assert finished.investigation.roll == table.investigation.roll
    assert finished.investigation.costs == table.investigation.costs
    assert finished.investigation.cost_momentum.current == finished.momentum
    vow_id = finished.threshold.linked_vow_id
    q.attain_goal(vow_id, steps)
    fulfilled = q.start(FulfillVow(vow_id=vow_id))
    assert fulfilled.quest.progress_roll.progress_score == 2
    assert fulfilled.quest.cleared_burden == burden and fulfilled.impacts == ()
    assert q.store.load().character.momentum.reset == 2
    if weak:
        assert fulfilled.stage == "weak_choice" and fulfilled.quests_legacy.total_ticks == 0
        assert q.quest_choice("decline_follow_up").quests_legacy.total_ticks == 4
    else:
        assert fulfilled.quests_legacy.total_ticks == 8


def test_terminal_resupply_parent_does_not_award_withheld_benefit(tmp_path, reference):
    q = Fixture(tmp_path, 4, 3, 10, 1, 9, 9, 10, 1, 1, 8, 8, reference=reference)
    table = q.table(ENDURE_HARM, resupply=True)
    assert not table.owned_items
    final = q.choose("roll")
    assert final.character_status == "dead" and final.stage == "terminal"
    assert final.investigation.stage != "completed" and final.investigation.recovery.benefit is None
    assert final.investigation.suffer.table == table.investigation.suffer.table
    assert final.investigation.costs == table.investigation.costs
    assert not final.owned_items and q.store.load().recovery_site.item_available
    assert q.store.load().pending is None


@pytest.mark.parametrize("targets", [0, 1, 2])
@pytest.mark.parametrize("unsupported", [False, True])
def test_compulsory_forsake_selects_actual_vow_and_retains_table(tmp_path, reference, targets, unsupported):
    first = prepared(Rank.DANGEROUS, 16)
    # A linked vow can coexist with research. Use an existing sworn burden as the other relevant promise.
    second = Vow(vow_id="older/doomed_vow", promise="Rescue the crew", status="active",
                 track=ProgressTrack(Rank.EXTREME, 4), threshold_source_id="older", burden=Impact.DOOMED)
    conditions = Conditions(health=1, spirit=1)
    if targets == 2:
        conditions = conditions.mark(Impact.DOOMED, authorized=True, quest_id=second.vow_id)
    q = Fixture(tmp_path, 4, 3, 10, 1, 9, 9, 1, 1, reference=reference,
                vows=(first, second)[:targets], conditions=conditions)
    table = q.table(ENDURE_STRESS)
    assert table.investigation.suffer.table.roll.value == 11
    if not targets:
        assert table.threshold.stage == "threshold_blocked" and "None is available" in table.threshold.unresolved
        with pytest.raises(TurnRejected):
            q.choose("select_vow", vow_id=first.vow_id)
        return
    assert table.threshold.eligible_vows == tuple(vow.vow_id for vow in (first, second)[:targets])
    with pytest.raises(TurnRejected, match="recorded targets"):
        q.choose("select_vow", vow_id="invented")
    target = first if targets == 1 else second
    pending = q.choose("select_vow", vow_id=target.vow_id)
    assert q.engine.view() == pending
    final = q.quest_choice("test_relationship" if unsupported else "reputation_suffers")
    actual = next(vow for vow in final.vows if vow.vow_id == target.vow_id)
    assert actual.status == "forsaken" and actual.track.ticks == 0
    assert final.quests_legacy.total_ticks == 0
    assert final.investigation.suffer.table == table.investigation.suffer.table
    assert final.investigation.costs == table.investigation.costs and final.momentum == table.momentum
    assert final.impacts == table.impacts
    if unsupported:
        assert final.threshold.stage == "threshold_blocked"
        assert final.threshold.quest.required_move.endswith("/test_your_relationship")
    else:
        assert final.stage == "completed" and actual.forsake_consequence == "reputation_suffers"
    assert q.dice.calls == [6, 10, 10, 6, 10, 10, 10, 10]


def test_repeat_burden_remains_linked_and_unresolved(tmp_path):
    conditions = Conditions().mark(Impact.DOOMED, authorized=True, quest_id="old_vow")
    q = Fixture(tmp_path, 3, 1, 9, context="survivable_collapse", conditions=conditions)
    q.direct("survivable_collapse")
    view = q.choose("swear")
    assert view.threshold.stage == "threshold_blocked" and not view.vows
    assert next(iter(q.store.load().character.conditions.impacts)).quest_id == "old_vow"
    assert q.dice.calls == [6, 10, 10]


@pytest.mark.parametrize("abandon", [False, True])
def test_unrelated_success_and_recommit_cannot_clear_burden(tmp_path, abandon):
    q = Fixture(tmp_path, 3, 1, 9, 6, 1, 2, 1, 1, 9, 10, 1, 3,
                context="survivable_collapse", vows=(prepared(Rank.DANGEROUS, 16),))
    q.direct("survivable_collapse")
    vow_id = q.choose("swear").threshold.linked_vow_id
    unrelated = q.start(FulfillVow(vow_id="research_vow"))
    assert unrelated.impacts == (Impact.DOOMED,)
    if abandon:
        q.start(ForsakeVow(vow_id=vow_id))
        assert q.quest_choice("reputation_suffers").impacts == (Impact.DOOMED,)
    else:
        q.attain_goal(vow_id, DEATH_STEPS)
        assert q.start(FulfillVow(vow_id=vow_id)).stage == "miss_choice"
        assert q.quest_choice("recommit").impacts == (Impact.DOOMED,)


def test_terminal_rollback_concurrent_replay_and_stale_requests(tmp_path):
    q = Fixture(tmp_path, 3, 1, 9, context="survivable_collapse")
    q.direct("survivable_collapse")
    before = q.store.load()
    op = q.request(ChooseThreshold, choice="sacrifice")
    with sqlite3.connect(q.store.path) as db:
        db.execute("CREATE TRIGGER fail BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.engine.submit(op)
    assert q.store.load() == before
    with sqlite3.connect(q.store.path) as db:
        db.execute("DROP TRIGGER fail")
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: q.engine.submit(op), range(2)))
    assert a == b and a.character_status == "dead"
    with pytest.raises(OperationConflict):
        q.engine.submit(op.model_copy(update={"choice": "swear"}))
    with pytest.raises(StaleRevision):
        q.engine.submit(op.model_copy(update={"operation_id": "new"}))


def test_malformed_threshold_source_is_rejected_on_load(tmp_path, reference):
    q = Fixture(tmp_path, 4, 3, 10, 1, 9, 9, 10, 1, reference=reference)
    q.table(ENDURE_HARM)
    with sqlite3.connect(q.store.path) as db:
        snapshot = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        snapshot["threshold_pending"]["suffer_id"] = "unrelated"
        db.execute("UPDATE campaign SET state = ?", (json.dumps(snapshot),))
    with pytest.raises(ValueError, match="recorded Endure source"):
        q.store.load()


def test_surviving_threshold_releases_withheld_resupply_once(tmp_path, reference):
    q = Fixture(tmp_path, 4, 3, 10, 1, 9, 9, 10, 1, 6, 1, 2, reference=reference)
    table = q.table(ENDURE_HARM, resupply=True)
    assert not table.owned_items
    op = q.request(ChooseThreshold, choice="roll")
    done = q.engine.submit(op)
    assert q.engine.submit(op) == done
    assert done.character_status == "active" and done.owned_items == ("oxygen_regulator",)
    assert done.investigation.recovery.benefit.momentum_gained == 1
    assert done.momentum == table.momentum + 1


@pytest.mark.parametrize("clear", [False, True])
def test_burden_change_rolls_back_with_journal_failure(tmp_path, clear):
    q = Fixture(tmp_path, 3, 1, 9, 6, 1, 2, 1, 1, context="survivable_collapse")
    q.direct("survivable_collapse")
    proposal = q.request(ChooseThreshold, choice="swear")
    if clear:
        vow_id = q.engine.submit(proposal).threshold.linked_vow_id
        q.attain_goal(vow_id, DEATH_STEPS)
        revision = q.store.load().revision
        proposal = StartAction(operation_id="fulfill", action_id="fulfill", expected_revision=revision,
                               proposal=FulfillVow(vow_id=vow_id))
    before = q.store.load()
    with sqlite3.connect(q.store.path) as db:
        db.execute("CREATE TRIGGER fail BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.engine.submit(proposal)
    assert q.store.load() == before


def test_v5_blocked_endure_receipt_migrates_without_rerolling(tmp_path, reference):
    q = Fixture(tmp_path, 4, 3, 10, 1, 9, 9, 10, 1, 6, 1, 2, reference=reference)
    table = q.table(ENDURE_HARM)
    op = q.store.history()[-1].operation
    with sqlite3.connect(q.store.path) as db:
        snapshot = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        for key in ("threshold_context", "threshold_pending"):
            snapshot.pop(key)
        snapshot["character"].pop("ending")
        db.execute("UPDATE campaign SET state = ?", (json.dumps(snapshot),))
        for revision, raw in db.execute("SELECT revision, event FROM turn_log").fetchall():
            event = json.loads(raw)
            for key in ("threshold", "ending", "character_status"):
                event["view"].pop(key)
            if revision == table.revision:
                event["view"]["stage"] = "unsupported"
            db.execute("UPDATE turn_log SET event = ? WHERE revision = ?", (json.dumps(event), revision))
        old = db.execute("SELECT event FROM turn_log WHERE revision = ?", (table.revision,)).fetchone()[0]
        db.execute("PRAGMA user_version = 5")
    accepted = q.engine.submit(op)
    assert accepted.investigation.suffer.table == table.investigation.suffer.table
    assert accepted.threshold is None
    after = q.choose("roll")
    assert after.stage == "completed" and after.investigation.suffer.table == table.investigation.suffer.table
    assert q.dice.calls == [6, 10, 10, 6, 10, 10, 10, 10, 6, 10, 10]
    with sqlite3.connect(q.store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 10
        assert old == db.execute("SELECT event FROM turn_log WHERE revision = ?", (table.revision,)).fetchone()[0]
