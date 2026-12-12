"""Persistent browser session orchestration over the mechanical journal."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from weakref import WeakValueDictionary
import re

from pydantic import ValidationError

from .adjudication import AdjudicationRequest, ContextualOutcome, PlayerInput, ScriptedSession
from .campaign_store import CampaignStore, OperationConflict, StaleRevision
from .controller import GameplayController, TurnRejected
from .live_provider import LiveAdjudicator, ProviderError
from .turn import (
    ChooseQuest, ChooseThreshold, ContinueCost, CostOption, ResolveWorldMove, StartAction, TurnView,
)
from .world import AlphaAction, GenerateScene, SeedScene
from .world_engine import accessible, generation_context, project


_TABLE = """CREATE TABLE IF NOT EXISTS player_input (
    input_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, text TEXT NOT NULL,
    result_revision INTEGER, narration TEXT, rejected TEXT,
    CHECK (result_revision IS NULL OR rejected IS NULL)
)"""


_INPUT_LOCKS = WeakValueDictionary()
_LOCKS_GUARD = Lock()
_PROGRESS = {}


def _input_lock(path):
    with _LOCKS_GUARD:
        lock = _INPUT_LOCKS.get(path)
        if lock is None:
            lock = Lock()
            _INPUT_LOCKS[path] = lock
        return lock


def input_progress(path):
    with _LOCKS_GUARD:
        progress = _PROGRESS.get(path)
        if progress is None:
            return None
        input_id, stage, started = progress
        return {"input_id": input_id, "phase": stage, "elapsed_ms": int((monotonic() - started) * 1000)}


@dataclass(frozen=True, slots=True)
class InputRecord:
    input_id: str
    revision: int
    text: str
    result_revision: int | None
    narration: str | None
    rejected: str | None


class InputJournal:
    """Input reservations survive provider errors and link to committed checkpoints."""

    def __init__(self, store: CampaignStore):
        self.store = store

    def reserve(self, request: PlayerInput) -> InputRecord:
        if "/" in request.input_id:
            raise TurnRejected("Browser input IDs must be simple identifiers")
        with closing(self.store._connect(write=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            state = self.store._load(connection)
            connection.execute(_TABLE)
            row = connection.execute("SELECT * FROM player_input WHERE input_id=?", (request.input_id,)).fetchone()
            if row:
                record = InputRecord(*row)
                if record.text != request.text or record.revision != request.expected_revision:
                    raise OperationConflict("Input ID conflicts with its saved request")
                return record
            if state.revision != request.expected_revision:
                raise StaleRevision("The campaign has advanced. Refresh before sending a new input")
            if connection.execute(
                "SELECT 1 FROM player_input WHERE result_revision IS NULL AND rejected IS NULL"
            ).fetchone():
                raise OperationConflict("Retry or set aside the outstanding input first")
            connection.execute("INSERT INTO player_input (input_id, revision, text) VALUES (?, ?, ?)",
                               (request.input_id, request.expected_revision, request.text))
            return InputRecord(request.input_id, request.expected_revision, request.text, None, None, None)

    def rows(self) -> tuple[InputRecord, ...]:
        with closing(self.store._connect()) as connection:
            exists = connection.execute("SELECT 1 FROM sqlite_schema WHERE name='player_input'").fetchone()
            if not exists:
                return ()
            return tuple(InputRecord(*row) for row in connection.execute(
                "SELECT * FROM player_input ORDER BY rowid DESC LIMIT 32",
            ))[::-1]

    def finish(self, input_id: str, *, revision: int | None = None, rejected: str | None = None) -> bool:
        with closing(self.store._connect(write=True)) as connection, connection:
            return bool(connection.execute(
                "UPDATE player_input SET result_revision=?, rejected=? WHERE input_id=? "
                "AND result_revision IS NULL AND rejected IS NULL", (revision, rejected, input_id),
            ).rowcount)

    def narrate(self, input_id: str, text: str) -> None:
        with closing(self.store._connect(write=True)) as connection, connection:
            connection.execute("UPDATE player_input SET narration=coalesce(narration, ?) "
                               "WHERE input_id=? AND result_revision IS NOT NULL", (text, input_id))


def _concealed(state) -> tuple[str, ...]:
    tokens = []
    known = {item.entity_id for item in state.world.observations}
    for entity in state.world.entities:
        if entity.hidden and entity.entity_id not in known:
            tokens.extend((entity.entity_id, entity.name, entity.description))
        tokens.extend(prop.value for prop in entity.properties if not prop.public and isinstance(prop.value, str)
                      and prop.key != "testimony")
    return tuple(sorted({token for token in tokens if len(token) >= 5}, key=len, reverse=True))


def _redact(text: str, state) -> str:
    for token in _concealed(state):
        text = re.sub(rf"(?<![\w/]){re.escape(token)}(?![\w/])", "[unobserved]", text, flags=re.IGNORECASE)
    return text


def _observable(value, state):
    if isinstance(value, str):
        return _redact(value, state)
    if isinstance(value, list):
        return [_observable(item, state) for item in value]
    if isinstance(value, dict):
        return {key: _observable(item, state) for key, item in value.items()}
    return value


def available_choices(view: TurnView | None) -> tuple[str, ...]:
    if view is None:
        return ()
    move = view.investigation
    if view.alpha_checkpoint and view.alpha_checkpoint.choices:
        return view.alpha_checkpoint.choices
    if view.threshold and view.threshold.stage not in {"threshold_completed", "terminal"}:
        threshold = view.threshold
        if threshold.legal_burn_choices:
            return ("burn", "do not burn")
        if threshold.quest and threshold.quest.choices:
            return threshold.quest.choices
        if threshold.choices == ("select_vow",):
            return tuple(f"select vow/{target}" for target in threshold.eligible_vows)
        return tuple(choice for choice in threshold.choices if choice != "roll")
    if view.quest:
        return ("burn", "do not burn") if view.quest.legal_burn_choices else view.quest.choices
    if move is None:
        return ()
    if move.stage == "awaiting_tech":
        return move.tech.legal_choices
    if move.legal_burn_choices:
        return ("burn", "do not burn")
    if move.stage == "awaiting_adventure" and move.world_move:
        return move.world_move.choices
    if move.stage == "awaiting_cost":
        return tuple(f"cost/{option.kind}/{option.target_id}" for option in move.legal_cost_options)
    return move.suffer.legal_choices if move.suffer else ()


def player_projection(state, view: TurnView | None) -> dict:
    move = view.investigation if view else None
    world = view.world if view else project(state.world)
    result = {
        "revision": view.revision if view else state.revision,
        "stage": view.stage if view else "arrival",
        "world": world.model_dump(mode="json"),
        "character": {"health": view.health if view else state.character.conditions.health,
                      "spirit": view.spirit if view else state.character.conditions.spirit,
                      "supply": view.supply if view else state.character.conditions.supply,
                      "momentum": view.momentum if view else state.character.momentum.current,
                      "impacts": list(view.impacts) if view else [],
                      "assets": [asset.model_dump(mode="json") for asset in (view.assets if view else state.character.assets)]},
        "vows": [{"promise": vow.promise, "status": vow.status, "rank": vow.track.rank,
                  "ticks": vow.track.ticks} for vow in (view.vows if view else state.vows)],
        "choices": list(available_choices(view)),
        "move": {"id": move.move_id, "outcome": move.final.outcome if move.final else move.roll.outcome,
                 "roll": move.model_dump(mode="json")["roll"],
                 "tech": move.tech.model_dump(mode="json") if move.tech else None,
                 "counteroffer": move.world_move.counteroffer if move.world_move else None,
                 "consequence": move.world_move.consequence if move.world_move else None,
                 "unsupported": "A required consequence remains unresolved." if move.unsupported_reason else None,
                 "costs": [cost.model_dump(mode="json") for cost in move.costs]} if move else None,
        "quest": {"stage": view.quest.stage, "context": view.quest.context,
                  "details": {key: item for key, item in view.quest.model_dump(mode="json").items()
                              if key in {"oath", "oath_result", "progress_roll", "milestone", "reward", "recommitment"}}}
                 if view and view.quest else None,
        "ending": view.ending.model_dump(mode="json") if view and view.ending else None,
    }
    if state.alpha:
        alpha = state.alpha
        checkpoint = view.alpha_checkpoint if view else None
        result["alpha"] = {
            "name": alpha.name, "background": alpha.background, "sector": alpha.sector, "situation": alpha.situation,
            "stats": {name: getattr(state.character, name) for name in ("edge", "heart", "iron", "shadow", "wits")},
            "truths": alpha.truths, "vehicle": alpha.vehicle.integrity, "in_control": alpha.in_control,
            "tracks": [item.model_dump(mode="json") for item in
                       (alpha.expedition, alpha.combat, *alpha.connections) if item],
            "quests_xp": state.quests_legacy.experience, "discoveries_ticks": alpha.discoveries_ticks,
            "bonds_ticks": alpha.bonds_ticks,
            "spent_xp": alpha.spent_experience,
            "checkpoint": checkpoint.model_dump(mode="json", exclude={"proposal": {"grounds", "setback"}})
            if checkpoint else None,
            "known_routes": [{"id": item.entity_id, "name": item.name} for item in world.observations
                            if item.entity_id.endswith("/route")],
            "oracle_draws": [item.model_dump(mode="json", include={"table_id", "roll"}) for location, draws in alpha.seeds
                             if location == world.location_id for item in draws],
        }
    return _observable(result, state)


class PlaySession:
    def __init__(self, store: CampaignStore, controller: GameplayController, provider, reference=None):
        self.store = store
        self.controller = controller
        self.provider = provider
        self.reference = reference
        self.inputs = InputJournal(store)
        self._choices = ScriptedSession(store, controller, provider)

    def _context(self, state) -> dict:
        world = state.world
        entities = [entity.model_dump(mode="json") for entity in world.entities
                    if accessible(world, entity) or entity.entity_id == world.location_id]
        details = [detail.entity.model_dump(mode="json") for detail in world.incidental if accessible(world, detail.entity)]
        rules = {}
        if self.reference:
            for family, names in (("adventure", ("face_danger", "gather_information", "secure_an_advantage",
                                                   "compel", "check_your_gear")), ("quest", ("swear_an_iron_vow",
                                                   "reach_a_milestone", "fulfill_your_vow"))):
                for name in names:
                    identifier = f"starforged/moves/{family}/{name}"
                    record = self.reference.get(identifier)
                    rules[identifier] = record.get("text", "")[:1600]
        return {
            "local_reality": entities[:30], "incidental": details[:10],
            "party": state.character.model_dump(mode="json"),
            "vows": [vow.model_dump(mode="json") for vow in state.vows],
            "evidence": world.evidence, "gear_candidates": [item.model_dump(mode="json") for item in world.gear_slots],
            "known_absences": world.absent,
            "oracle_questions": [question.model_dump(mode="json") for question in world.questions
                                 if world.get(question.target_id) and accessible(world, world.get(question.target_id))
                                 and not world.get(question.target_id).hidden],
            "recent": [record.text[:220] for record in self.inputs.rows()[-6:] if record.result_revision is not None],
            "verified_moves": rules,
        }

    def inspect(self) -> dict:
        state = self.store.load()
        view = self.controller.view()
        rows = self.inputs.rows()
        active = next((row for row in rows if row.result_revision is None and row.rejected is None), None)
        projection = player_projection(state, view)
        if state.alpha and self.reference:
            from .alpha_reference import coverage

            sheet = []
            for ownership in state.character.assets:
                asset = self.reference.get(ownership.asset_id, expected_type="asset")
                sheet.append({"name": asset["name"], "abilities": [
                    {"id": ability["_id"], "text": ability["text"],
                     "enabled": ability["_id"] in ownership.enabled_abilities,
                     "coverage": coverage(ability["_id"])} for ability in asset["abilities"]
                ]})
            projection["alpha"]["asset_sheet"] = sheet
        return {"view": projection, "active_input": active.input_id if active else None,
                "journal": [{"input_id": row.input_id, "text": row.text, "revision": row.result_revision,
                             "narration": row.narration, "error": row.rejected}
                            for row in rows if row != active]}

    @contextmanager
    def _processing(self, input_id: str):
        path = self.store.path
        lock = _input_lock(path)
        if not lock.acquire(blocking=False):
            raise OperationConflict("This campaign is already processing an input. Wait for it to finish.")
        started = monotonic()

        def stage(phase):
            with _LOCKS_GUARD:
                _PROGRESS[path] = (input_id, phase, started)

        transport = self.provider.transport if isinstance(self.provider, LiveAdjudicator) else None
        original_callback = transport.on_phase if transport else None
        stage("processing")
        if transport:
            transport.on_phase = stage
        try:
            yield
        finally:
            if transport:
                transport.on_phase = original_callback
            with _LOCKS_GUARD:
                _PROGRESS.pop(path, None)
            lock.release()

    def submit(self, request: PlayerInput) -> dict:
        with self._processing(request.input_id):
            return self._submit(request)

    def _submit(self, request: PlayerInput) -> dict:
        record = self.inputs.reserve(request)
        if record.rejected:
            raise TurnRejected(record.rejected)
        if record.result_revision is not None:
            return self._input_result(record.result_revision)
        prefix = f"play/{record.input_id}"
        try:
            view = self._advance(record, prefix)
        except (TurnRejected, ValidationError) as exc:
            if not self.store.receipt(f"{prefix}/intent"):
                state = self.store.load()
                message = (_redact(str(exc), state) if isinstance(exc, TurnRejected)
                           else "The proposed action does not meet the world constraints")
                self.inputs.finish(record.input_id, rejected=message)
                raise TurnRejected(message) from None
            raise ProviderError("A required continuation could not be validated. Retry the saved input.") from None
        self.inputs.finish(record.input_id, revision=view.revision)
        warning = None
        try:
            self._narrate(record.input_id)
        except ProviderError as exc:
            # The user can request narration again without replaying the move.
            warning = {"message": str(exc), **getattr(exc, "diagnostics", {})}
        result = self._input_result(view.revision)
        if warning is not None:
            result["provider_warning"] = warning
        return result

    def _input_result(self, revision: int) -> dict:
        result = self.inspect()
        with closing(self.store._connect()) as connection:
            committed = self.store._view_at(connection, revision)
        result["committed"] = player_projection(self.store.load(), committed)
        return result

    def retry(self, input_id: str) -> dict:
        record = next((row for row in self.inputs.rows() if row.input_id == input_id), None)
        if record is None:
            raise TurnRejected("There is no saved input to retry")
        return self.submit(PlayerInput(input_id=record.input_id, expected_revision=record.revision, text=record.text))

    def set_aside(self, input_id: str) -> dict:
        with self._processing(input_id):
            if not self.inputs.finish(input_id, rejected="Input set aside. Any committed checkpoint remains saved."):
                raise TurnRejected("There is no unfinished input to set aside")
            return self.inspect()

    def narrate(self, input_id: str) -> dict:
        with self._processing(input_id):
            return self._narrate(input_id)

    def _narrate(self, input_id: str) -> dict:
        row = next((record for record in self.inputs.rows() if record.input_id == input_id), None)
        if row is None or row.result_revision is None:
            raise TurnRejected("There is no committed input to narrate")
        if row.narration is None:
            with closing(self.store._connect()) as connection:
                view = self.store._view_at(connection, row.result_revision)
            state = self.store.load()
            payload = player_projection(state, view)
            if isinstance(self.provider, LiveAdjudicator):
                text = self.provider.narrate(payload)
            else:
                observation = next((item for item in view.world.observations
                                    if item.entity_id == view.world.location_id), None)
                text = (payload["move"]["counteroffer"] or payload["move"]["consequence"]
                        or f"{payload['move']['id'].rsplit('/', 1)[-1].replace('_', ' ').title()}: "
                           f"{payload['move']['outcome'].replace('_', ' ')}."
                        if payload["move"] else payload["quest"]["context"] if payload["quest"] else
                        observation.description if observation else "The station record is updated.")
            self.inputs.narrate(input_id, _redact(text or "The checkpoint is saved.", state))
        return self.inspect()

    def _generate(self, state, prefix: str) -> TurnView:
        if state.alpha:
            if not isinstance(self.provider, LiveAdjudicator):
                raise ProviderError("Configure live AI before exploring an open campaign.")
            from .alpha_generation import generate_open

            place = state.world.location_id
            if place not in dict(state.alpha.seeds):
                identity = f"{prefix}/seed/{place}"
                self.controller.submit(StartAction(operation_id=identity, action_id=identity,
                                                    expected_revision=state.revision, proposal=SeedScene()))
                state = self.store.load()
            proposal = generate_open(self.provider.transport, state, generation_context(state.world))
        else:
            proposal = GenerateScene.model_validate(self.provider.generate(generation_context(state.world)))
        identity = f"{prefix}/scene/{state.world.location_id}"
        return self.controller.submit(StartAction(operation_id=identity, action_id=identity,
                                                  expected_revision=state.revision, proposal=proposal))

    def _advance(self, record: InputRecord, prefix: str) -> TurnView:
        state = self.store.load()
        view = self.controller.view()
        receipt = self.store.receipt(f"{prefix}/intent")
        if receipt is None:
            pending = bool(state.pending or state.quest_pending or state.threshold_pending or state.world.oracle)
            fields = {"operation_id": f"{prefix}/intent", "action_id": f"{prefix}/intent",
                      "expected_revision": state.revision, "player_text": record.text}
            text = record.text.strip().casefold().rstrip(".!?")
            alpha = state.alpha.latest if state.alpha else None
            if alpha and alpha.choices:
                choice = text.replace(" ", "_")
                if choice not in alpha.choices:
                    raise TurnRejected("Choose an available continuation for the recorded move")
                proposal = AlphaAction(move_id=alpha.proposal.move_id, reason="Player selected a recorded option",
                                       choice=choice)
                view = self.controller.submit(StartAction(**fields, proposal=proposal))
            elif pending:
                fields["action_id"] = view.action_id
                if text == "resume" and not available_choices(view):
                    return self._automatic(prefix, state, view)
                if text.replace(" ", "_") not in available_choices(view) and text not in available_choices(view):
                    raise TurnRejected("Choose one of the saved checkpoint's available decisions")
                if text.startswith("cost/"):
                    _, kind, target = text.split("/", 2)
                    continuation = ContinueCost(**fields, step_id=view.investigation.outstanding_cost.step_id,
                                                option=CostOption(kind=kind, target_id=target))
                elif text.startswith("select vow/"):
                    continuation = ChooseThreshold(**fields, choice="select_vow", vow_id=text.split("/", 1)[1])
                elif view.threshold and view.threshold.quest and text.replace(" ", "_") in view.threshold.quest.choices:
                    continuation = ChooseQuest(**fields, choice=text.replace(" ", "_"))
                elif view.threshold and view.threshold.choices and text in view.threshold.choices:
                    continuation = ChooseThreshold(**fields, choice=text)
                else:
                    continuation = self._choices._continue(view, text.replace("_", " "), fields)
                view = self.controller.submit(continuation)
            else:
                if state.alpha and not isinstance(self.provider, LiveAdjudicator):
                    raise ProviderError("Configure live AI before playing an open campaign.")
                if state.world.location_id not in state.world.generated and not (alpha and alpha.unresolved):
                    view = self._generate(state, prefix)
                    state = self.store.load()
                    fields["expected_revision"] = state.revision
                request = AdjudicationRequest(
                    text=record.text, revision=state.revision, player_world=project(state.world),
                    private_context=self._open_context(state, record.text) if state.alpha else
                    self._context(state) if isinstance(self.provider, LiveAdjudicator) else None,
                )
                if state.alpha:
                    feedback = ""
                    for attempt in range(2):
                        proposal = self.provider.propose_open(request, feedback=feedback)
                        try:
                            view = self.controller.submit(StartAction(**fields, proposal=proposal))
                            break
                        except (TurnRejected, ValidationError) as exc:
                            feedback = str(exc) if isinstance(exc, TurnRejected) else "The proposal broke a state invariant."
                            if attempt:
                                raise ProviderError(f"Open action could not be validated. {feedback}") from None
                else:
                    proposal = self.provider.propose(request)
                    if proposal is None or isinstance(proposal, GenerateScene):
                        raise TurnRejected("This intention needs clarification or a supported approach")
                    view = self.controller.submit(StartAction(**fields, proposal=proposal))
        else:
            view = self.controller.view()
        return self._automatic(prefix, self.store.load(), view)

    def _open_context(self, state, text):
        from .alpha_reference import relevant

        context = self._context(state)
        context.update({"verified_moves": relevant(self.reference, text, state),
                        "open_campaign": player_projection(state, self.controller.view())["alpha"],
                        "vows": [vow.model_dump(mode="json") for vow in state.vows],
                        "accomplishment_ids": state.world.evidence,
                        "accessible_routes": [{"id": item.entity_id, "destinations": item.connects}
                                              for item in state.world.entities
                                              if item.connects and accessible(state.world, item) and not item.hidden]})
        return context

    def _automatic(self, prefix: str, state, view: TurnView) -> TurnView:
        for _ in range(12):
            fields = {"operation_id": f"{prefix}/auto/{state.revision}", "action_id": view.action_id,
                      "expected_revision": state.revision}
            move = view.investigation
            if available_choices(view) or (state.alpha and state.alpha.latest and state.alpha.latest.unresolved):
                return view
            if view.stage in {"oracle_question", "oracle_drawn"}:
                view = self.controller.submit(self._choices._continue(view, "continue", fields))
            elif view.threshold and view.threshold.choices == ("roll",):
                view = self.controller.submit(ChooseThreshold(**fields, choice="roll"))
            elif move and move.world_move and move.stage == "awaiting_consequence":
                view = self._resolve_contextual(state, move, fields)
            elif state.world.location_id not in state.world.generated:
                view = self._generate(state, prefix)
            else:
                return view
            state = self.store.load()
        raise ProviderError("The required continuation reached its step limit; the last checkpoint is saved")


    def _resolve_contextual(self, state, move, fields) -> TurnView:
        live = isinstance(self.provider, LiveAdjudicator)
        context = self._context(state) if live else {}
        for attempt in range(2 if live else 1):
            if attempt:
                context["repair"] = "The prior proposal failed world or outcome validation. Use a supported effect."
            outcome = ContextualOutcome.model_validate(
                self.provider.consequence(move, context) if live else self.provider.consequence(move)
            )
            try:
                return self.controller.submit(ResolveWorldMove(
                    **fields, target_id=move.world_move.proposal.target_id,
                    effect=outcome.effect, cost=outcome.cost, plan=outcome.plan, deal=outcome.deal,
                ))
            except (TurnRejected, ValidationError):
                if not live or attempt:
                    raise
        raise AssertionError("Contextual repair did not return a result")
