"""End-to-end open campaigns through the production HTTP completion adapter."""

import json

from fastapi.testclient import TestClient

from starforged import web
from starforged.alpha_rules import ADVANCE, BOND, CONNECT, DECISIVE, DEVELOP, ENTER, FINISH, INSPIRATION, STRIKE, UNDERTAKE
from starforged.alpha_setup import EXPLORER, SCAVENGER, TECH, WEAPON_MASTER
from starforged.campaign_store import CampaignStore
from starforged.controller import GameplayController
from starforged.user_data import saves_path
from test_play import fake_server, valid


ORIGIN = "http://127.0.0.1:8765"
HEADERS = {"Origin": ORIGIN, "X-Starforged-Settings": "1"}


class OpenProvider:
    def __init__(self):
        self.invalid_scene = True
        self.contradiction = True
        self.seeds = []
        self.fail_destination = True

    def answer(self, body, headers):
        prompt = body["messages"][0]["content"]
        data = json.loads(body["messages"][1]["content"])
        if "Interpret committed oracle" in prompt:
            self.seeds.append(data["oracle_draws"])
            if self.invalid_scene:
                self.invalid_scene = False
                return 200, {"choices": [{"finish_reason": "stop", "message": {"content": "Invalid JSON"}}]}
            if self.fail_destination and "/derelicts/" in data["oracle_draws"][0]["table_id"]:
                self.fail_destination = False
                return 503, {}
            suffix = str(len(self.seeds))
            def entity(kind, name, **properties):
                return {"kind": kind, "name": f"{name} {suffix}", "description": f"An entity at this waypoint: {name}.",
                        "properties": [{"key": key, "value": value} for key, value in properties.items()]}
            people = [entity("npc", "Courier", personal_combat=True, needs_material="conductive")]
            objects = [entity("object", f"Instrument {index}", portable=True, wondrous=True, material="conductive")
                       for index in range(5)]
            objects.append(entity("object", "Control panel", electronic=True, energized=True, powered=False))
            people[0]["properties"].append({"key": "motive", "value": "Secret funding arrangement", "public": False})
            return valid({"local": people + objects, "destinations": [
                {"name": f"Drift {suffix}", "description": "A relay wreck near the trade lane.", "region": "derelict"}]})
        if "Choose a supported typed proposal" in prompt:
            context = data["private_context"]
            text = data["text"]
            obs = data["player_world"]["observations"]
            npc = next(item for item in reversed(obs) if item["kind"] == "npc")
            objects = [item for item in obs if item["name"].startswith("Instrument")]
            vows = context["vows"]
            def action(mid, **values):
                assert mid in context["verified_moves"], mid
                return {"kind": "alpha_action", "move_id": mid, "reason": text, **values}
            if text == "Look":
                if self.contradiction:
                    self.contradiction = False
                    proposal = {"kind": "travel", "access_id": "invented", "destination_id": "invented"}
                else:
                    proposal = {"kind": "world_observe"}
            elif text == "Tune the electronics":
                panel = next(item for item in reversed(obs) if item["name"].startswith("Control panel"))
                proposal = {"kind": "world_move", "move_id": "starforged/moves/adventure/secure_an_advantage",
                            "target_id": panel["entity_id"], "approach": "wits", "intent": "Tune the panel",
                            "method": "configure", "stakes": "The equipment may be damaged",
                            "grounds": [{"entity_id": panel["entity_id"], "property_key": "electronic", "expected": True}]}
            elif text == "Scout the wreck":
                proposal = action(UNDERTAKE, target_id=context["accessible_routes"][0]["id"],
                                  rank="dangerous", approach="wits", objective="Map the drifting relay")
            elif text == "Finish our expedition":
                proposal = action(FINISH)
            elif text == "Swear to catalog the convoy":
                proposal = {"kind": "world_quest", "intent": "swear", "promise": "Catalog the convoy", "rank": "formidable"}
            elif text.startswith("Take "):
                at_location = [item for item in objects if item["holder"] == data["player_world"]["location_id"]]
                target = at_location[int(text.split()[-1])]
                proposal = {"kind": "world_plan", "intent": "Recover a portable instrument",
                            "grounds": [{"entity_id": target["entity_id"], "property_key": "portable", "expected": True}],
                            "steps": [{"kind": "transfer", "target_id": target["entity_id"],
                                       "from_holder": target["holder"], "to_holder": "traveler"}]}
            elif text in {"Record vow milestone", "Fulfill the vow"}:
                vow = next(v for v in vows if v["promise"] == "Catalog the convoy")
                proof = context["accomplishment_ids"][-1]
                proposal = {"kind": "world_quest", "intent": "milestone" if text.startswith("Record") else "fulfill",
                            "vow_id": vow["vow_id"], "evidence_id": proof}
            elif text == "Make a connection with the courier":
                proposal = action(CONNECT, target_id=npc["entity_id"], objective="Courier", rank="troublesome")
            elif text == "Give the courier a survey instrument":
                target = next(item for item in objects if item["holder"] == "traveler")
                proposal = {"kind": "world_plan", "intent": "Give the courier a useful instrument",
                            "grounds": [{"entity_id": target["entity_id"], "property_key": "portable", "expected": True},
                                        {"entity_id": npc["entity_id"], "property_key": "needs_material", "expected": "conductive"}],
                            "steps": [{"kind": "transfer", "target_id": target["entity_id"],
                                       "from_holder": "traveler", "to_holder": npc["entity_id"]}]}
            elif text == "Develop our relationship":
                proposal = action(DEVELOP, target_id=npc["entity_id"], objective=context["accomplishment_ids"][-1])
            elif text == "Forge a bond with my ally":
                proposal = action(BOND, target_id=npc["entity_id"])
            elif text == "Fight the courier":
                proposal = action(ENTER, target_id=npc["entity_id"], objective="Disarm the courier",
                                  rank="troublesome", approach="iron", ability_id=WEAPON_MASTER + "/abilities/0",
                                  grounds=[{"entity_id": npc["entity_id"], "property_key": "personal_combat", "expected": True}])
            elif text == "Strike with my weapon":
                proposal = action(STRIKE, approach="iron")
            elif text == "Seize the combat objective":
                proposal = action(DECISIVE)
            elif text == "Rest and find comfort":
                target = next(item for item in objects if item["holder"] == "traveler")
                proposal = action("starforged/moves/recover/hearten",
                                  grounds=[{"entity_id": target["entity_id"], "property_key": "portable", "expected": True}])
            elif text == "Upgrade Explorer":
                proposal = action(ADVANCE, target_id=EXPLORER, ability_id=INSPIRATION)
            else:
                raise AssertionError(text)
            return valid({"proposal": proposal})
        if "Respect the accepted outcome" in prompt:
            return valid({"effect": "prepare"})
        return valid({"text": "The checkpoint is on record."})


def test_two_open_campaigns_and_saved_composed_play(monkeypatch):
    # Different dice types run through the same live adapter and native engine.
    forced_dice = []

    def dice(sides):
        return forced_dice.pop(0) if forced_dice else 6 if sides == 6 else 1

    monkeypatch.setattr(web, "GameplayController", lambda store, **kwargs:
                        GameplayController(store, dice_source=dice, **kwargs))
    fake = OpenProvider()
    with fake_server(fake) as url, TestClient(web.app, base_url=ORIGIN) as client:
        settings = client.put("/api/ai/settings", headers=HEADERS, json={"revision": 0,
                              "settings": {"service": "custom", "base_url": url, "model": "fake/game-master"}})
        assert settings.status_code == 200
        options = client.get("/api/alpha/setup").json()
        assert len(options["truths"]) == 14
        rules = client.get("/api/alpha/rules", params={"query": "weapon_master"}).json()
        assert any(row["id"] == WEAPON_MASTER + "/abilities/0" for row in rules)
        saved = {}
        for name, assets in (("ember", (TECH, EXPLORER, WEAPON_MASTER)), ("harbor", (SCAVENGER, EXPLORER, TECH))):
            root = f"/api/play/{name}"
            setup = {
                "name": name.capitalize(), "background": "Survey pilot", "stats": {
                    "edge": 2, "heart": 3, "iron": 2, "shadow": 1, "wits": 1},
                "assets": assets, "background_vow": "Restore my people's route", "starting_vow": "Find the survey crew",
                "truths": [{"truth_id": truth["id"], "option": int(name == "harbor")} for truth in options["truths"]],
            }
            created = client.post(f"/api/alpha/{name}", headers=HEADERS, json=setup)
            assert created.status_code == 200, created.text
            assert client.post(f"/api/alpha/{name}", headers=HEADERS, json=setup).status_code == 409
            response = client.post(root + "/input", json={"input_id": "arrival", "expected_revision": 0, "text": "Look"})
            assert response.status_code == 200, response.text
            assert "Secret funding arrangement" not in response.text
            saved[name] = response.json()
        assert saved["ember"]["view"]["world"]["location_id"] != saved["harbor"]["view"]["world"]["location_id"]
        assert saved["ember"]["view"]["alpha"]["truths"] != saved["harbor"]["view"]["alpha"]["truths"]
        assert fake.seeds[0] == fake.seeds[1]  # A rejected scene response never redraws.
        assert len(saved["ember"]["view"]["world"]["observations"]) > 6
        harbor = "/api/play/harbor"
        before = saved["harbor"]["view"]["revision"]
        denied = client.post(harbor + "/input", json={"input_id": "unowned", "expected_revision": before,
                                                       "text": "Fight the courier"})
        assert denied.status_code == 503 and "unowned" in denied.text
        rejected = client.get(harbor).json()
        assert rejected["view"]["revision"] == before and rejected["active_input"] == "unowned"
        assert client.post(harbor + "/set-aside/unowned", json={}).status_code == 200
        root = "/api/play/ember"
        current = saved["ember"]
        seq = 0

        def send(text):
            nonlocal current, seq
            seq += 1
            response = client.post(root + "/input", json={"input_id": f"step{seq}",
                                   "expected_revision": current["view"]["revision"], "text": text})
            assert response.status_code == 200, response.text
            current = response.json()
            return current["view"]

        tech = send("Tune the electronics")
        assert tech["move"]["roll"]["tech_add"]["amount"] == 1
        if tech["choices"]:
            send(tech["choices"][0])
        response = client.post(root + "/input", json={"input_id": "travel", "expected_revision": current["view"]["revision"],
                                                      "text": "Scout the wreck"})
        assert response.status_code == 503
        pending = client.get(root).json()
        assert pending["active_input"] == "travel"
        assert pending["view"]["world"]["location_id"] != saved["ember"]["view"]["world"]["location_id"]
        retried = client.post(root + "/retry/travel", json={})
        assert retried.status_code == 200, retried.text
        current = retried.json()
        assert fake.seeds[-1] == fake.seeds[-2] and current["active_input"] is None
        send("Finish our expedition")
        send("Swear to catalog the convoy")
        send("Take 0")
        send("Record vow milestone")
        send("Take 0")
        send("Record vow milestone")
        assert any(v["status"] == "fulfilled" for v in send("Fulfill the vow")["vows"])
        send("Make a connection with the courier")
        send("Give the courier a survey instrument")
        send("Develop our relationship")
        assert "bolster_influence" in send("Forge a bond with my ally")["choices"]
        send("Bolster influence")
        fight = send("Fight the courier")
        assert fight["alpha"]["checkpoint"]["experimental"]
        assert fight["alpha"]["checkpoint"]["roll"]["original"]["adds"] == 1
        assert fight["alpha"]["checkpoint"]["applied_abilities"] == [WEAPON_MASTER + "/abilities/0"]
        send("Strike with my weapon")
        finished = send("Seize the combat objective")
        assert finished["alpha"]["checkpoint"]["outcome"] == "strong_hit"
        send("Rest and find comfort")
        assert send("Upgrade Explorer")["choices"] == ["confirm_advance"]
        send("Confirm advance")
        assert INSPIRATION in next(asset["enabled_abilities"] for asset in current["view"]["character"]["assets"]
                                   if asset["asset_id"] == EXPLORER)
        state = CampaignStore(saves_path() / "open-campaigns/ember.sqlite3").load()
        assert state.alpha.spent_experience == 2
        assert client.get(root).json()["view"]["revision"] == current["view"]["revision"]
        assert len(state.alpha.seeds) >= 2

        # A weak expedition is checkpointed before travel or payment. The player's chosen
        # suffer cost completes it once and does not draw the ordinary roll again.
        forced_dice[:] = [6, 1, 10]
        current = client.get(harbor).json()
        original_location = current["view"]["world"]["location_id"]

        def harbor_step(identity, text):
            nonlocal current
            response = client.post(harbor + "/input", json={"input_id": identity,
                                   "expected_revision": current["view"]["revision"], "text": text})
            assert response.status_code == 200, response.text
            current = response.json()
            return current["view"]

        weak = harbor_step("weak-travel", "Scout the wreck")
        assert weak["alpha"]["checkpoint"]["outcome"] == "weak_hit"
        assert weak["world"]["location_id"] == original_location
        assert weak["alpha"]["tracks"][0]["track"]["ticks"] == 0 and not forced_dice
        assert harbor_step("choose-travel-cost", "Suffer travel cost")["choices"] == ["cost_momentum", "cost_supply"]
        after_cost = harbor_step("pay-travel-cost", "Cost supply")
        assert after_cost["character"]["supply"] == 3
        assert after_cost["world"]["location_id"] != original_location
        assert after_cost["alpha"]["tracks"][0]["track"]["ticks"] == 8
        assert after_cost["alpha"]["checkpoint"]["roll"] == weak["alpha"]["checkpoint"]["roll"]
