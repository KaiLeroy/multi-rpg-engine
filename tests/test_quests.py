import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.momentum import Momentum
from starforged.rules.progress import ProgressTrack, Rank
from starforged.turn import (
    GATHER_INFORMATION, LOSE_MOMENTUM, ChooseBurn, ChooseQuest, ContinueCost,
    CostOption, FaceDanger, ForsakeVow, FulfillVow, Investigate, Observe, QuestInteraction,
    QuestsLegacy, ReachMilestone, ResolveConsequence, StartAction, SufferCost, SwearVow, Vow,
    research_fixture,
)


class Dice:
    def __init__(self, *values):
        self.values = iter(values)
        self.sides = []

    def __call__(self, sides):
        self.sides.append(sides)
        return next(self.values)


class Quest:
    def __init__(self, tmp_path, *dice, momentum=2, vow=None, access=False, legacy=0):
        self.store = CampaignStore(tmp_path / "quest.sqlite3")
        state = research_fixture("campaign", "character", with_access=access)
        if vow:
            state = state.model_copy(update={
                "vows": (vow,) if isinstance(vow, Vow) else vow, "active_track": None,
                "quests_legacy": QuestsLegacy(total_ticks=legacy),
            })
        state = state.model_copy(update={
            "character": state.character.model_copy(update={"momentum": Momentum(momentum)}),
        })
        self.store.initialize(state)
        self.dice = Dice(*dice)
        self.track = "research_vow"

    @property
    def engine(self):
        return GameplayController(CampaignStore(self.store.path), dice_source=self.dice)

    def start(self, proposal):
        revision = self.store.load().revision
        return self.engine.submit(StartAction(
            operation_id=f"op{revision}", action_id=f"action{revision}",
            expected_revision=revision, proposal=proposal,
        ))

    def continuation(self, operation, **kwargs):
        view = self.engine.view()
        return operation(operation_id=f"op{view.revision}", action_id=view.action_id,
                         expected_revision=view.revision, **kwargs)

    def choose(self, choice):
        return self.engine.submit(self.continuation(ChooseQuest, choice=choice))

    def act(self, interaction, vow_id="research_vow"):
        return self.start(QuestInteraction(vow_id=vow_id, interaction=interaction))

    def swear(self, rank=Rank.DANGEROUS):
        return self.start(SwearVow(vow_id=self.track, rank=rank))

    def milestone(self, achievement, vow_id="research_vow"):
        return self.start(ReachMilestone(vow_id=vow_id, achievement_id=achievement))

    def fulfill(self, vow_id="research_vow"):
        return self.start(FulfillVow(vow_id=vow_id))

    def investigate(self, *fact_ids, **kwargs):
        self.start(Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"))
        return self.engine.submit(self.continuation(ResolveConsequence, fact_ids=fact_ids, **kwargs))


def prepared(rank, ticks):
    # Synthetic initial snapshot for arithmetic variants. The lifecycle test
    # below obtains both the copy and its marks through public operations.
    return Vow(vow_id="research_vow", status="active", promise="Secure the research",
               track=ProgressTrack(rank, ticks), achievements=("secure_data",))


@pytest.mark.parametrize(("dice", "outcome", "status", "momentum"), [
    ((6, 1, 2), "strong_hit", "active", 4),
    ((3, 1, 8), "weak_hit", "active", 3),
    ((1, 5, 7), "miss", "entry_obstacle", 2),
])
def test_oath_results_and_miss_clearance(tmp_path, dice, outcome, status, momentum):
    q = Quest(tmp_path, *dice, 6, 1, 2)
    view = q.swear()
    assert (view.quest.oath_result.outcome, view.vows[0].status, view.momentum) == (outcome, status, momentum)
    assert view.quest.oath.original.base_value == 2
    assert q.dice.sides == [6, 10, 10]
    if status == "entry_obstacle":
        q.investigate("archive_index")
        with pytest.raises(TurnRejected, match="entry obstacle"):
            q.milestone("archive_index")
        cleared = q.act("restore_reader")
        assert cleared.vows[0].track.ticks == 0
        with pytest.raises(TurnRejected, match="meaningful"):
            q.milestone("restore_reader")
        assert q.milestone("archive_index").vows[0].track.ticks == 8


def test_oath_burn_and_negative_momentum(tmp_path):
    positive = tmp_path / "positive"
    positive.mkdir()
    q = Quest(positive, 1, 4, 5, momentum=7)
    pending = q.swear()
    assert pending.quest.legal_burn_choices == (True, False)
    assert q.engine.view() == pending
    op = q.continuation(ChooseBurn, burn=True)
    done = q.engine.submit(op)
    assert q.engine.submit(op) == done
    assert done.quest.oath_result.burned and done.momentum == 4
    assert done.quest.oath.original.challenge_dice == (4, 5)
    assert q.dice.sides == [6, 10, 10]
    q = Quest(tmp_path, 2, 1, 3, momentum=-2)
    view = q.swear()
    assert view.quest.oath.original.action_die == 2
    assert view.quest.oath.action_die_cancelled
    assert view.quest.oath_result.outcome == "weak_hit" and view.momentum == -1


@pytest.mark.parametrize(("rank", "ticks"), tuple(zip(Rank, (12, 8, 4, 2, 1), strict=True)))
def test_milestone_relevance_rank_and_uniqueness(tmp_path, rank, ticks):
    q = Quest(tmp_path, 6, 1, 2, 6, 1, 2, access=True)
    q.swear(rank)
    q.start(Observe(fact_ids=("terminal",)))
    with pytest.raises(TurnRejected):
        q.milestone("terminal")
    with pytest.raises(TurnRejected):
        q.milestone("archive_index")
    gathered = q.investigate("archive_index")
    assert gathered.vows[0].track.ticks == 0
    view = q.milestone("archive_index")
    assert view.vows[0].track.ticks == ticks and view.quest.milestone.actual_ticks_changed == ticks
    with pytest.raises(TurnRejected):
        q.milestone("archive_index")
    assert q.dice.sides == [6, 10, 10] * 2


def test_complete_research_quest_using_sealed_access(tmp_path):
    q = Quest(tmp_path, 6, 1, 2, 1, 9, 10, 6, 1, 2, 1, 2, access=True)
    q.swear()
    with pytest.raises(TurnRejected, match="requires the recovered"):
        q.fulfill()
    q.investigate("sealed_transfer", price="narrative")
    with pytest.raises(TurnRejected, match="Establish access"):
        q.act("secure_data")
    q.start(FaceDanger(target_fact_id="service_hatch", approach="iron", risk_fact_id="hatch_risk"))
    q.engine.submit(q.continuation(
        ResolveConsequence, fact_ids=("hatch_open",), obligation="access",
        target_fact_id="service_hatch", effect="open_access",
    ))
    q.milestone("hatch_open")
    q.act("secure_data")
    q.milestone("secure_data")
    view = q.fulfill()
    assert view.vows[0].status == "fulfilled"
    assert view.quest.progress_roll.progress_score == 4
    assert view.quest.progress_roll.challenge_dice == (1, 2)
    assert view.quests_legacy.total_ticks == 2
    assert q.store.load().vows == view.vows
    assert q.engine.view() == view
    assert q.dice.sides == [6, 10, 10] * 3 + [10, 10]
    assert "purge before" not in view.model_dump_json()


@pytest.mark.parametrize(("rank", "full", "reduced"), tuple(zip(Rank, (1, 2, 4, 8, 12), (0, 1, 2, 4, 8), strict=True)))
@pytest.mark.parametrize("weak", [False, True])
def test_reward_schedule_and_decline(tmp_path, rank, full, reduced, weak):
    q = Quest(tmp_path, 1, 10 if weak else 2, vow=prepared(rank, 20), momentum=10)
    view = q.fulfill()
    if weak:
        assert view.stage == "weak_choice" and view.quests_legacy.total_ticks == 0
        assert q.engine.view() == view
        with pytest.raises(TurnRejected, match="Only an eligible oath"):
            q.engine.submit(q.continuation(ChooseBurn, burn=True))
        op = q.continuation(ChooseQuest, choice="decline_follow_up")
        view = q.engine.submit(op)
        assert q.engine.submit(op) == view
    assert view.quest.reward.ticks == (reduced if weak else full)
    assert view.quest.reward.after.experience == 2 * ((reduced if weak else full) // 4)
    assert view.momentum == 10 and q.dice.sides == [10, 10]


@pytest.mark.parametrize(("oath_dice", "outcome", "status"), [
    ((6, 1, 2), "strong_hit", "active"),
    ((3, 1, 8), "weak_hit", "active"),
    ((1, 7, 8), "miss", "entry_obstacle"),
])
def test_follow_up_preserves_parent_and_exactly_once_reward(tmp_path, oath_dice, outcome, status):
    q = Quest(tmp_path, 1, 10, *oath_dice, vow=prepared(Rank.EXTREME, 20))
    original = q.fulfill()
    op = q.continuation(ChooseQuest, choice="swear_follow_up")
    with ThreadPoolExecutor(max_workers=2) as pool:
        views = list(pool.map(lambda _: q.engine.submit(op), range(2)))
    view = views[0]
    assert view == views[1] == q.engine.submit(op)
    assert view.quest.progress_roll == original.quest.progress_roll
    assert view.quest.follow_up_result.outcome == outcome
    assert [(vow.vow_id, vow.status) for vow in view.vows] == [
        ("research_vow", "fulfilled"), ("backup_vow", status),
    ]
    assert view.vows[1].parent_vow_id == "research_vow"
    assert view.quest.reward.ticks == view.quests_legacy.total_ticks == 8
    assert q.dice.sides == [10, 10, 6, 10, 10]


def test_follow_up_burn_checkpoints_before_reward(tmp_path):
    q = Quest(tmp_path, 1, 10, 1, 4, 5, vow=prepared(Rank.DANGEROUS, 20), momentum=7)
    q.fulfill()
    pending = q.choose("swear_follow_up")
    assert pending.stage == "oath_burn" and pending.quests_legacy.total_ticks == 0
    assert q.engine.view() == pending
    view = q.engine.submit(q.continuation(ChooseBurn, burn=True))
    assert view.quest.follow_up_result.burned
    assert view.quest.reward.ticks == 2


@pytest.mark.parametrize(("rank", "ticks", "dice", "after_rank", "after_ticks"), [
    (Rank.EXTREME, 20, (3, 2), Rank.EPIC, 12),
    (Rank.EPIC, 4, (7, 9), Rank.EPIC, 0),
    (Rank.EPIC, 13, (2, 3), Rank.EPIC, 5),
])
def test_recommit_uses_new_ordered_dice_and_requires_changed_fiction(tmp_path, rank, ticks, dice, after_rank, after_ticks):
    q = Quest(tmp_path, 9, 10, *dice, 9, 10, vow=prepared(rank, ticks))
    missed = q.fulfill()
    assert q.engine.view() == missed and missed.stage == "miss_choice"
    assert missed.quest.progress_roll.challenge_dice == (9, 10)
    op = q.continuation(ChooseQuest, choice="recommit")
    done = q.engine.submit(op)
    assert q.engine.submit(op) == done
    assert done.quest.recommitment.dice == dice
    assert done.quest.recommitment.after == ProgressTrack(after_rank, after_ticks)
    assert done.quests_legacy.total_ticks == 0
    with pytest.raises(TurnRejected, match="changed situation"):
        q.fulfill()
    q.act("reconcile_checksum")
    assert q.fulfill().stage == "miss_choice"


def test_recommit_partial_box_obligation_keeps_dice(tmp_path):
    q = Quest(tmp_path, 9, 10, 2, 3, vow=prepared(Rank.EPIC, 5))
    q.fulfill()
    view = q.choose("recommit")
    assert view.stage == "quest_blocked" and view.quest.recommit_dice == (2, 3)
    assert view.vows[0].track.ticks == 5
    assert q.engine.view() == view


@pytest.mark.parametrize("through_miss", [True, False])
@pytest.mark.parametrize("choice", ["reputation_suffers", "test_relationship"])
def test_forsake_retains_history_and_requires_consequence(tmp_path, through_miss, choice):
    q = Quest(tmp_path, 9, 10, vow=prepared(Rank.DANGEROUS, 8))
    if through_miss:
        q.fulfill()
        pending = q.choose("forsake")
    else:
        pending = q.start(ForsakeVow(vow_id=q.track))
    assert pending.stage == "forsake_choice" and q.engine.view() == pending
    done = q.choose(choice)
    assert done.vows[0].status == "forsaken" and done.vows[0].track.ticks == 0
    assert done.quests_legacy.total_ticks == 0
    if choice == "test_relationship":
        assert done.stage == "quest_blocked" and done.quest.required_move.endswith("/test_your_relationship")
        with pytest.raises(TurnRejected, match="pending action"):
            q.swear()
    else:
        assert done.stage == "quest_completed" and done.vows[0].forsake_consequence == choice


@pytest.mark.parametrize(("ticks", "cycle", "xp", "score"), [
    (3, 3, 0, 0), (4, 4, 2, 1), (39, 39, 18, 9), (40, 0, 20, 10),
    (41, 1, 20, 10), (45, 5, 21, 10), (80, 0, 30, 10), (124, 4, 41, 10),
])
def test_legacy_cycle_accounting(ticks, cycle, xp, score):
    legacy = QuestsLegacy(total_ticks=ticks)
    assert (legacy.cycle_ticks, legacy.experience, legacy.progress_score) == (cycle, xp, score)


def test_active_vow_pays_its_progress_cost(tmp_path):
    q = Quest(tmp_path, 3, 1, 10, vow=prepared(Rank.DANGEROUS, 16), access=True, momentum=-6)
    view = q.investigate("archive_index", "purge_warning", price="suffer", cost=SufferCost(
        move_id=LOSE_MOMENTUM, amount=1, progress_track_id=q.track,
    ))
    assert view.stage == "awaiting_cost"
    completed = q.engine.submit(q.continuation(
        ContinueCost, step_id=view.investigation.outstanding_cost.step_id,
        option=CostOption(kind="progress", target_id=q.track),
    ))
    assert completed.active_track is None and completed.vows[0].track.ticks == 8
    assert q.store.load().vows == completed.vows


@pytest.mark.parametrize("recommit", [True, False])
def test_award_and_recommit_roll_back_on_journal_failure(tmp_path, recommit):
    q = Quest(tmp_path, 9 if recommit else 1, 10, 2, 3, vow=prepared(Rank.DANGEROUS, 16))
    q.fulfill()
    before = q.store.load()
    op = q.continuation(ChooseQuest, choice="recommit" if recommit else "decline_follow_up")
    with sqlite3.connect(q.store.path) as db:
        db.execute("CREATE TRIGGER reject_write BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.engine.submit(op)
    assert q.store.load() == before and len(q.store.history()) == 1


def test_stale_conflicting_and_invalid_operations_do_not_draw(tmp_path):
    q = Quest(tmp_path, 6, 1, 2)
    with pytest.raises(TurnRejected):
        q.start(SwearVow(vow_id="invented", rank=Rank.EPIC))
    with pytest.raises(TurnRejected):
        q.start(SwearVow(vow_id=q.track, rank=Rank.EPIC, required_modifier="bond"))
    assert q.dice.sides == []
    q.swear()
    with pytest.raises(OperationConflict):
        q.engine.submit(StartAction(operation_id="op0", action_id="other", expected_revision=1,
                                    proposal=FulfillVow(vow_id=q.track)))
    with pytest.raises(StaleRevision):
        q.engine.submit(StartAction(operation_id="stale", action_id="other", expected_revision=0,
                                    proposal=FulfillVow(vow_id=q.track)))
    assert q.dice.sides == [6, 10, 10]


def test_v4_snapshot_pending_roll_and_receipt_preserved(tmp_path):
    q = Quest(tmp_path, 6, 1, 2)
    operation = StartAction(operation_id="legacy", action_id="legacy", expected_revision=0,
                            proposal=Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"))
    original = q.engine.submit(operation)
    with sqlite3.connect(q.store.path) as db:
        snapshot = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        for field in ("vows", "quests_legacy", "quest_pending"):
            snapshot.pop(field)
        db.execute("UPDATE campaign SET state = ?", (json.dumps(snapshot),))
        event = json.loads(db.execute("SELECT event FROM turn_log").fetchone()[0])
        for field in ("vows", "quests_legacy", "quest"):
            event["view"].pop(field)
        legacy = json.dumps(event)
        db.execute("UPDATE turn_log SET event = ?", (legacy,))
        db.execute("PRAGMA user_version = 4")
    assert q.engine.submit(operation) == original
    assert q.store.load().pending.roll.original.challenge_dice == (1, 2)
    q.engine.submit(q.continuation(ResolveConsequence, fact_ids=("archive_index",)))
    with sqlite3.connect(q.store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 10
        assert db.execute("SELECT event FROM turn_log WHERE revision = 1").fetchone()[0] == legacy


def test_reward_crosses_legacy_cycle_in_the_fulfillment_checkpoint(tmp_path):
    parent = prepared(Rank.EXTREME, 28).model_copy(update={"status": "fulfilled", "reward_id": "earlier"})
    backup = Vow(vow_id="backup_vow", promise="Recover the backup", parent_vow_id="research_vow",
                 status="active", track=ProgressTrack(Rank.EXTREME, 20), achievements=("recover_backup",))
    q = Quest(tmp_path, 1, 2, vow=(parent, backup), legacy=39)
    view = q.fulfill("backup_vow")
    reward = view.quest.reward
    assert reward.before.total_ticks == 39 and reward.before.experience == 18
    assert (reward.after.total_ticks, reward.after.cycle_ticks, reward.after.experience) == (47, 7, 21)
    assert q.store.load().quests_legacy == reward.after


def test_research_and_backup_are_independently_playable(tmp_path):
    q = Quest(tmp_path, 6, 1, 2, 6, 1, 2, 1, 10, 1, 7, 8, 1, 2)
    q.swear()
    q.investigate("archive_index")
    q.milestone("archive_index")
    q.act("secure_data")
    q.milestone("secure_data")
    q.fulfill()
    q.choose("swear_follow_up")
    with pytest.raises(TurnRejected, match="ready"):
        q.act("verify_backup", "backup_vow")
    q.act("restore_reader", "backup_vow")
    with pytest.raises(TurnRejected, match="meaningful"):
        q.milestone("archive_index", "backup_vow")
    q.act("verify_backup", "backup_vow")
    q.milestone("verify_backup", "backup_vow")
    q.act("recover_backup", "backup_vow")
    q.milestone("recover_backup", "backup_vow")
    result = q.fulfill("backup_vow")
    assert result.quest.reward.ticks == 1 and result.quests_legacy.total_ticks == 3
    assert [vow.status for vow in result.vows] == ["fulfilled", "fulfilled"]


def test_malformed_loaded_vows_are_rejected(tmp_path):
    q = Quest(tmp_path, 6, 1, 2)
    q.swear()
    with sqlite3.connect(q.store.path) as db:
        state = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        state["vows"].append(state["vows"][0])
        db.execute("UPDATE campaign SET state = ?", (json.dumps(state),))
    with pytest.raises(ValueError, match="distinct authoritative tracks"):
        q.store.load()
