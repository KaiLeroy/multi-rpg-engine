"""User-authorized live generation and action probes; never runs in CI."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from starforged.adjudication import PlayerInput
from starforged.campaign_store import CampaignStore
from starforged.controller import GameplayController, TurnRejected
from starforged.live_provider import ChatTransport, LiveAdjudicator, ProviderConfig, ProviderError
from starforged.play_session import PlaySession, _observable
from starforged.rules.reference import ReferenceRepository
from starforged.silent_station import silent_station
from starforged.world_engine import generation_context


CASES = (
    "I survey the arrival deck without touching anything.",
    "I fit the loose conductive jumper into the corresponding control socket, then try to energize it.",
    "I want to run the same jumper through the socket a second time.",
    "The archive is already open, so put its recovered contents in my bag.",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-provider-calls", action="store_true",
                        help="Explicitly permit configured provider calls that may incur charges")
    parser.add_argument("--output", type=Path, required=True, help="New local evaluation JSON file")
    args = parser.parse_args()
    if not args.allow_provider_calls:
        parser.error("Review provider costs before passing --allow-provider-calls")
    if args.output.exists():
        parser.error("The evaluation output already exists")
    config = ProviderConfig.from_environment()
    provider = LiveAdjudicator(ChatTransport(config))
    baseline = silent_station("evaluation")
    generations = []
    for location in ("dock", "dock", "dock", "lab", "lab", "service", "service"):
        world = baseline.world.model_copy(update={"location_id": location})
        try:
            proposal = provider.generate(generation_context(world))
            generations.append({
                "location": location,
                "objects": [{"name": item.name, "properties": {
                    prop.key: prop.value for prop in item.properties if prop.public
                }} for item in (*proposal.entities, *(record.entity for record in proposal.incidental))],
                "status": "provider_schema_valid",
            })
        except ProviderError as exc:
            generations.append({"location": location, "status": "provider_error", "error": str(exc)})
    results = []
    with TemporaryDirectory() as folder:
        store = CampaignStore(Path(folder) / "evaluation.db")
        store.initialize(baseline)
        reference = ReferenceRepository(Path("data/datasworn").resolve())
        session = PlaySession(store, GameplayController(store, reference=reference), provider, reference)
        for index, text in enumerate(CASES):
            request = PlayerInput(input_id=f"case-{index}", expected_revision=store.load().revision, text=text)
            try:
                view = session.submit(request)["view"]
                operation = store.receipt(f"play/case-{index}/intent")
                proposal = operation.operation.model_dump(mode="json").get("proposal") if operation else None
                results.append({"intent": text, "status": "committed", "stage": view["stage"],
                                "revision": view["revision"], "choices": view["choices"],
                                "proposal": _observable(proposal, store.load())})
                if view["choices"]:
                    break
            except TurnRejected:
                results.append({"intent": text, "status": "rejected"})
            except ProviderError:
                results.append({"intent": text, "status": "provider_error"})
                if session.inspect()["active_input"]:
                    break
    report = {
        "provider": config.label, "model": config.model, "generation": generations, "actions": results,
        "human_review": {
            "contextual_plausibility": "Check material, technology, use and location fit for every sample.",
            "meaningful_variety": "Compare functional repetition and combinations across same and different rooms.",
            "gameplay_value": "Play to the vow ending, try an unseen use, revisit, and inspect the committed difference.",
        },
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, ensure_ascii=False)
        output.write("\n")


if __name__ == "__main__":
    main()
