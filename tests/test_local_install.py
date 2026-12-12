from io import BytesIO
import json
import os
from pathlib import Path
import stat
from urllib.error import HTTPError, URLError
from urllib.request import Request
from zipfile import ZipFile, ZipInfo

from fastapi.testclient import TestClient
import pytest

from starforged import ai_settings, credentials, updater, web
from starforged.ai_settings import AISettings, SettingsStore, UpdateSettings
from starforged.campaign_store import CampaignStore
from starforged.controller import GameplayController
from starforged.legacy_import import import_legacy
from starforged.turn import DrawWorldOracle, StartAction
from starforged.user_data import data_lock, data_root, saves_path, settings_path
from starforged.world import AskWorld, Question
from test_endure import Dice
from test_play import FakeResponder, fake_server


FIRST, SECOND = "a" * 40, "b" * 40
KEY = "synthetic-credential-only"
MODEL = AISettings(service="openrouter", model="example/model")


def archive(sha, extra=()):
    raw = BytesIO()
    with ZipFile(raw, "w") as zipped:
        for name in updater.REQUIRED:
            zipped.writestr(f"multi-rpg-engine-{sha}/{name}", name)
        for name, kind in extra:
            entry = ZipInfo(f"multi-rpg-engine-{sha}/{name}")
            entry.external_attr = kind
            zipped.writestr(entry, "extra")
    return raw.getvalue()


def remember(store, revision, **values):
    return store.update(UpdateSettings(revision=revision, settings=MODEL, **values))


@pytest.fixture
def fake_dpapi(monkeypatch):
    def crypt(data, entropy, *, decrypt=False):
        if decrypt:
            if not data.startswith(entropy):
                raise credentials.CredentialError("Enter the key again.")
            return bytes(value ^ 0xA5 for value in data[len(entropy):])
        return entropy + bytes(value ^ 0xA5 for value in data)
    monkeypatch.setattr(credentials, "available", lambda: True)
    monkeypatch.setattr(ai_settings, "available", lambda: True)
    monkeypatch.setattr(credentials, "_protect", crypt)


def test_remember_restart_scope_disable_clear_and_reset(fake_dpapi, monkeypatch):
    monkeypatch.delenv("STARFORGED_AI_TOKEN", raising=False)
    store = SettingsStore(settings_path())
    assert remember(store, 0, key_action="replace", key=KEY, remember=True).remembered
    blob = store.vault.path.read_bytes()
    assert KEY.encode() not in blob and KEY not in settings_path().read_text()
    restarted = SettingsStore(settings_path())
    assert restarted.active().config.credential == KEY
    other = AISettings(service="custom", base_url="https://example.com/v1", model="example/model")
    state = restarted.update(UpdateSettings(revision=1, settings=other, confirm_origin_change=True))
    assert not state.remembered and state.config.credential == ""
    assert remember(restarted, 2).config.credential == KEY
    assert remember(restarted, 3, remember=False).config.credential == KEY
    assert not restarted.vault.path.exists() and SettingsStore(settings_path()).active().config is None
    assert remember(restarted, 4, key_action="replace", key=KEY, remember=True).remembered
    assert remember(restarted, 5, key_action="clear").config is None
    assert not restarted.vault.path.exists()
    assert remember(restarted, 6, key_action="replace", key=KEY, remember=True).remembered
    assert restarted.reset(7).settings.service == "scripted"
    assert not restarted.vault.path.exists()


def test_corrupt_record_requests_reentry_and_can_be_replaced(fake_dpapi):
    store = SettingsStore(settings_path())
    remember(store, 0, key_action="replace", key=KEY, remember=True)
    store.vault.path.write_bytes(b"broken")
    restarted = SettingsStore(settings_path())
    assert restarted.active().error and restarted.active().config is None
    assert remember(restarted, 1, key_action="replace", key=KEY, remember=True).remembered


@pytest.mark.skipif(os.name != "nt", reason="Windows CurrentUser DPAPI")
def test_native_windows_current_user_credential():
    store = SettingsStore(settings_path())
    remember(store, 0, key_action="replace", key=KEY, remember=True)
    assert KEY.encode() not in store.vault.path.read_bytes()
    assert SettingsStore(settings_path()).active().config.credential == KEY
    store.reset(1)
    assert not store.vault.path.exists()


@pytest.fixture
def pending_campaign(monkeypatch, tmp_path):
    source = tmp_path / "old-zip"
    old_save = source / "saves/legacy.sqlite3"
    dice = Dice(1, 2, 9, 10, 1)
    monkeypatch.setattr(web, "GameplayController", lambda store, **kwargs:
                        GameplayController(store, dice_source=dice, **kwargs))
    with fake_server(FakeResponder()) as url:
        monkeypatch.setenv("STARFORGED_SAVE_DIR", str(old_save.parent))
        monkeypatch.setenv("STARFORGED_AI_SETTINGS_FILE", str(source / "settings/ai.json"))
        with TestClient(web.app, base_url="http://127.0.0.1:8765") as client:
            config = client.put("/api/ai/settings", headers={"X-Starforged-Settings": "1",
                "Origin": "http://127.0.0.1:8765"}, json={"revision": 0, "settings": {
                    "service": "custom", "base_url": url, "model": "fake/game-master"},
                    "key_action": "replace", "key": KEY})
            assert config.status_code == 200
            assert client.post("/api/play/legacy/start", json={}).status_code == 200
            rolled = client.post("/api/play/legacy/input", json={
                "input_id": "original-roll", "expected_revision": 0, "text": "Reconfigure the berth console"})
            assert rolled.status_code == 200 and rolled.json()["view"]["stage"] == "awaiting_tech"
            assert client.post("/api/play/oracle/start", json={}).status_code == 200
            looked = client.post("/api/play/oracle/input", json={
                "input_id": "look", "expected_revision": 0, "text": "Look"})
            assert looked.status_code == 200
            oracle = CampaignStore(old_save.with_name("oracle.sqlite3"))
            controller = GameplayController(oracle, dice_source=dice, reference=web._scripted_reference(Path("data/datasworn").resolve()))
            question = Question(question_id="trace", target_id="dock", property_key="detail_trace",
                                prompt="What mark remains?", table_id="starforged/oracles/core/descriptor")
            chosen = controller.submit(StartAction(operation_id="oracle", action_id="oracle",
                expected_revision=looked.json()["view"]["revision"],
                proposal=AskWorld(question_id="trace", question=question, reason="A visible detail is undefined.")))
            drawn = controller.submit(DrawWorldOracle(operation_id="draw", action_id="oracle",
                                                     expected_revision=chosen.revision))
            assert drawn.world.oracle.roll.value == 1
        monkeypatch.delenv("STARFORGED_SAVE_DIR")
        monkeypatch.delenv("STARFORGED_AI_SETTINGS_FILE")
    return source, CampaignStore(old_save)


def test_import_collision_corrupt_save_and_preserved_pending_history(pending_campaign):
    source, original = pending_campaign
    saves_path().mkdir(parents=True)
    collision = saves_path() / original.path.name
    collision.write_bytes(b"keep")
    (original.path.parent / "broken.sqlite3").write_bytes(b"bad")
    outcomes = import_legacy(source, renames={})
    assert any("Conflict:" in item for item in outcomes) and any("Could not import broken" in item for item in outcomes)
    assert collision.read_bytes() == b"keep"
    import_legacy(source, renames={"legacy": "imported"})
    copied = CampaignStore(saves_path() / "imported.sqlite3")
    assert copied.load() == original.load() and copied.history() == original.history()
    assert copied.last_view().stage == "awaiting_tech"
    assert any("Already imported: legacy" in item for item in import_legacy(source, renames={"legacy": "third"}))
    assert not (saves_path() / "third.sqlite3").exists()
    assert KEY.encode() not in settings_path().read_bytes()
    source.rename(source.with_name("removed-from-path"))
    assert copied.last_view().stage == "awaiting_tech"


def test_two_updates_preserve_pending_state_and_allow_code_rollback(pending_campaign, monkeypatch, tmp_path):
    source, original = pending_campaign
    import_legacy(source)
    versions = updater.Versions(data_root())
    calls = []
    monkeypatch.setattr(updater, "require_ci", lambda sha: calls.append(sha))
    monkeypatch.setattr(updater, "_fetch", lambda url, *, limit, sha: archive(sha))

    def preflight(app, work):
        assert app.name == "app" and not (app / "saves").exists()

    first = versions.install(FIRST, verify_candidate=preflight)
    assert versions.install(FIRST, verify_candidate=preflight) == first and calls == [FIRST]
    source.rename(tmp_path / "old-folder-moved")
    original_path = saves_path() / original.path.name
    oracle_path = saves_path() / "oracle.sqlite3"
    oracle_history = CampaignStore(oracle_path).history()
    before = CampaignStore(original_path).history()
    second = versions.install(SECOND, verify_candidate=preflight)
    assert first.is_dir() and second.is_dir()
    saved = CampaignStore(second.parent / "before-activation" / original_path.name)
    assert saved.history() == before == CampaignStore(original_path).history()
    assert saved.last_view().stage == "awaiting_tech"
    copied_oracle = CampaignStore(second.parent / "before-activation" / oracle_path.name)
    assert copied_oracle.history() == oracle_history
    assert copied_oracle.last_view().world.oracle.roll.value == 1
    assert SettingsStore(settings_path()).active().settings.model == "fake/game-master"
    versions.rollback()
    assert versions.verify(versions.state()["active"]) == first
    assert CampaignStore(original_path).history() == before


@pytest.mark.parametrize("extra", [
    (("../escape", 0),), (("/absolute", 0),), (("C:/absolute", 0),),
    (("Bad", 0), ("bad", 0)), (("Foo/a", 0), ("foo/b", 0)),
    (("link", stat.S_IFLNK << 16),), (("special", 0x400),),
])
def test_bad_archive_paths(tmp_path, extra):
    source = tmp_path / "archive.zip"
    source.write_bytes(archive(FIRST, extra))
    with pytest.raises(updater.UpdateError):
        updater.extract(source, tmp_path / "app", FIRST)
    assert not (tmp_path / "app").exists()


def test_extraction_bounds_wrong_sha_and_truncated_archive(tmp_path, monkeypatch):
    source = tmp_path / "archive.zip"
    payload = archive(FIRST)
    for contents, sha in ((payload, SECOND), (payload[:-10], FIRST)):
        source.write_bytes(contents)
        with pytest.raises(updater.UpdateError):
            updater.extract(source, tmp_path / "app", sha)
    monkeypatch.setattr(updater, "MAX_EXPANSION", 4)
    source.write_bytes(payload)
    with pytest.raises(updater.UpdateError, match="expansion"):
        updater.extract(source, tmp_path / "app", FIRST)


def test_gate_only_accepts_success_for_exact_main_push(monkeypatch):
    template = {"head_sha": FIRST, "head_branch": "main", "event": "push", "path": ".github/workflows/tests.yml",
                "status": "completed", "conclusion": "success"}
    runs = []
    urls = []
    def fetch(url, **kwargs):
        urls.append(url)
        return json.dumps({"workflow_runs": runs, "sha": FIRST}).encode()
    monkeypatch.setattr(updater, "_fetch", fetch)
    assert updater.candidate() == FIRST
    for change in ({"head_sha": SECOND}, {"event": "pull_request"}, {"path": "other.yml"},
                   {"conclusion": "failure"}, {"status": "queued"}):
        runs[:] = [template | change]
        with pytest.raises(updater.UpdateError, match="no successful"):
            updater.require_ci(FIRST)
    runs[:] = [template]
    updater.require_ci(FIRST)
    assert f"tests.yml/runs?head_sha={FIRST}&branch=main&event=push" in urls[-1]
    with pytest.raises(updater.UpdateError, match="Invalid update commit"):
        updater.require_ci("main")


def test_network_failures_and_redirect_policy(monkeypatch):
    request = Request(updater.API + f"/zipball/{FIRST}")
    redirect = updater._ArchiveRedirect(FIRST)
    assert redirect.redirect_request(request, None, 302, "", {},
                                     f"https://codeload.github.com/{updater.REPO}/legacy.zip/{FIRST}")
    with pytest.raises(updater.UpdateError, match="outside"):
        redirect.redirect_request(request, None, 302, "", {}, "https://bad.invalid/zip")

    class Failed:
        def open(self, req, timeout):
            assert not req.has_header("Authorization")
            raise failure

    monkeypatch.setenv("STARFORGED_AI_TOKEN", KEY)
    monkeypatch.setattr(updater, "build_opener", lambda *_: Failed())
    for failure, message in [(HTTPError(request.full_url, 429, KEY, {}, BytesIO()), "429"),
                             (URLError(KEY), "unavailable")]:
        with pytest.raises(updater.UpdateError, match=message) as error:
            updater.candidate()
        assert KEY not in str(error.value)


def test_failed_preflight_and_failed_pointer_change_keep_active(monkeypatch):
    versions = updater.Versions(data_root())
    monkeypatch.setattr(updater, "require_ci", lambda _: None)
    monkeypatch.setattr(updater, "_fetch", lambda url, *, limit, sha: archive(sha))
    versions.install(FIRST, verify_candidate=lambda *_: None)
    baseline = versions.pointer.read_bytes()
    def fail_preflight(*_):
        raise updater.UpdateError("Preflight failed")
    with pytest.raises(updater.UpdateError, match="Preflight failed"):
        versions.install(SECOND, verify_candidate=fail_preflight)
    assert versions.pointer.read_bytes() == baseline
    write = updater._write
    def fail_activation(path, value):
        if path == versions.pointer:
            raise OSError("simulated interrupted activation")
        write(path, value)
    monkeypatch.setattr(updater, "_write", fail_activation)
    with pytest.raises(OSError, match="interrupted"):
        versions.install(SECOND, verify_candidate=lambda *_: None)
    assert versions.pointer.read_bytes() == baseline


def test_update_opt_out_offline_and_active_process_lock(monkeypatch, tmp_path):
    def unexpected():
        pytest.fail("unexpected network check")
    monkeypatch.setattr(updater, "candidate", unexpected)
    versions = updater.Versions(data_root())
    preferences = {"check": False, "auto": True, "skip": None}
    updater._offer_update(versions, preferences, tmp_path / "prefs")
    monkeypatch.setenv("UV_OFFLINE", "1")
    updater._offer_update(versions, preferences, tmp_path / "prefs", manual=True)
    monkeypatch.setattr("sys.argv", ["updater", "--source", str(tmp_path)])
    with data_lock(data_root()):
        assert updater.main() == 1
    assert updater.main() == 0


def test_incomplete_download_and_invalid_preferences_leave_seed_available(monkeypatch, tmp_path):
    class Partial(BytesIO):
        headers = {"Content-Length": "20"}

    class Opener:
        def open(self, *args, **kwargs):
            return Partial(b"short")

    monkeypatch.setattr(updater, "build_opener", lambda *_: Opener())
    with pytest.raises(updater.UpdateError, match="incomplete"):
        updater.candidate()
    root = data_root()
    root.mkdir()
    (root / "update-preferences.json").write_text("{broken")
    monkeypatch.delenv("UV_OFFLINE", raising=False)
    selection = tmp_path / "selection"
    monkeypatch.setattr("sys.argv", ["updater", "--source", str(tmp_path), "--selection", str(selection)])
    assert updater.main() == 0
    assert Path(selection.read_text()) == tmp_path
    assert "Invalid update-preferences.json" in (root / "update-errors.log").read_text()


def test_clear_inference_limits_does_not_rewrite_remembered_key(fake_dpapi):
    store = SettingsStore(settings_path())
    limited = MODEL.model_copy(update={"output_tokens": 2400, "timeout": 20, "context_chars": 50000})
    store.update(UpdateSettings(revision=0, settings=limited, key_action="replace", key=KEY, remember=True))
    blob = store.vault.path.read_bytes()
    restarted = SettingsStore(settings_path())
    assert restarted.active().settings.output_tokens == 2400
    assert restarted.clear_limits(1).remembered
    assert store.vault.path.read_bytes() == blob
    after = SettingsStore(settings_path()).active()
    assert after.config.credential == KEY and after.settings.model == MODEL.model
    assert (after.config.output_tokens, after.config.timeout, after.config.context_chars) == (None, None, None)
