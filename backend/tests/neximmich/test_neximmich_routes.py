"""The contract of Immich in every app (decisions 1 to 10 of the plan "Immich – Modul"): the operator's card, a person's
connection with a key of its own, the states of the card, the dialog's ways, taking a photo as the app keeps an
upload, the limits, and the same routes for the iPhone apps. Runs against a stand-in for Immich (``fake_immich``).
Copied unchanged into every app; never edit it there."""

from __future__ import annotations

import importlib
from typing import Any

from fake_immich import ALL, Asset, FakeImmich, made_key, png
from immich_contract import code, value


def _config(app: Any) -> Any:
    return importlib.import_module(app.package).current()


def _open(app: Any, immich: FakeImmich) -> None:
    answer = app.client("operator").put(f"{app.prefix}/admin", json={"allowed": True, "address": immich.address})
    assert answer.status_code == 200, answer.text


def _connect(app: Any, immich: FakeImmich, *assets: Asset, role: str = "member",
             permissions: tuple[str, ...] = ALL) -> str:
    key = made_key()
    immich.library(key, *assets, permissions=permissions)
    answer = app.client(role).put(app.prefix, json={"key": key})
    assert answer.status_code == 200, answer.text
    assert answer.json()["state"] == "connected"
    return key


def _photo(**more: Any) -> Asset:
    return Asset(taken="2026-11-20T10:00:00+00:00", original=png(40, 30), **more)


def test_a_new_server_has_immich_switched_off(app: Any) -> None:
    state = app.client("member").get(app.prefix)
    assert state.status_code == 200
    assert state.json()["state"] == "off" and state.json()["reason"] == "server"
    assert app.client("anonymous").get(app.prefix).status_code == 401


def test_without_an_address_the_card_says_so_and_nothing_connects(app: Any) -> None:
    assert app.client("operator").put(f"{app.prefix}/admin", json={"allowed": True}).status_code == 200
    member = app.client("member")
    assert member.get(app.prefix).json()["state"] == "no_address"
    refused = member.put(app.prefix, json={"key": made_key()})
    assert refused.status_code == 409 and code(refused) == "immich_no_address"


def test_only_an_operator_sets_immich_up(app: Any, immich: FakeImmich) -> None:
    member = app.client("member")
    for answer in (member.get(f"{app.prefix}/admin"),
                   member.put(f"{app.prefix}/admin", json={"allowed": True, "address": immich.address})):
        assert answer.status_code == 403 and code(answer) == "immich_not_operator"
    assert app.client("operator").get(f"{app.prefix}/admin").json()["allowed"] is False


def test_the_operator_keeps_one_address_checked(app: Any, immich: FakeImmich) -> None:
    operator = app.client("operator")
    kept = operator.put(f"{app.prefix}/admin", json={"allowed": True, "address": immich.address + "/"})
    assert kept.status_code == 200
    assert kept.json()["address"] == immich.address
    assert kept.json()["check"] == {"ok": True, "code": "found", "version": "1.140.1", "secure": False}
    assert kept.json()["connected"] == 0
    assert kept.json()["keys_page"].startswith(immich.address + "/")
    for wrong, why in (("ftp://photos.example.com", "immich_address_invalid"),
                       ("https://photos.example.com/photos", "immich_address_invalid"),
                       ("https://user:secret@photos.example.com", "immich_address_invalid"),
                       ("http://169.254.169.254", "immich_address_refused")):
        refused = operator.put(f"{app.prefix}/admin", json={"address": wrong})
        assert refused.status_code == 422 and code(refused) == why, wrong
    assert operator.get(f"{app.prefix}/admin").json()["address"] == immich.address
    # Nothing answers there: kept anyway, and said.
    gone = FakeImmich()
    address = gone.address
    gone.close()
    down = operator.put(f"{app.prefix}/admin", json={"address": address})
    assert down.json()["address"] == address and down.json()["check"]["ok"] is False
    assert down.json()["check"]["code"] == "unreachable"


def test_a_key_is_checked_at_once_and_its_missing_rights_named(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    member = app.client("member")
    refused = member.put(app.prefix, json={"key": made_key()})
    assert refused.status_code == 422 and code(refused) == "immich_key_refused"
    assert member.put(app.prefix, json={"key": "not a key"}).status_code == 422
    for says in (True, False):
        immich.says_permissions = says
        key = made_key()
        immich.library(key, _photo(), permissions=tuple(right for right in ALL if right != "album.read"))
        lacking = member.put(app.prefix, json={"key": key})
        assert lacking.status_code == 422 and code(lacking) == "immich_rights_missing", says
        assert value(lacking, "missing") == ["album.read"], says
        assert member.get(app.prefix).json()["state"] == "none"
    state = member.get(app.prefix).json()
    assert {"asset.read", "asset.view", "asset.download", "album.read", "user.read"} <= set(state["needed"])


def test_a_good_key_connects_as_the_immich_account_and_is_never_shown_again(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    key = _connect(app, immich, _photo())
    member = app.client("member")
    state = member.get(app.prefix)
    assert state.json()["account"] == {"name": "Kim Example", "email": "kim@example.com"}
    assert state.json()["version"] == "1.140.1" and state.json()["since"]
    stored = app.stored_link("member")
    assert stored and key not in stored
    for answer in (state, member.get(f"{app.prefix}/timeline"), app.client("operator").get(f"{app.prefix}/admin")):
        assert key not in answer.text
    assert app.client("operator").get(f"{app.prefix}/admin").json()["connected"] == 1
    checked = member.post(f"{app.prefix}/check")
    assert checked.status_code == 200 and checked.json()["state"] == "connected"


def test_the_account_right_and_the_server_switch_keep_immich_closed(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    _connect(app, immich, _photo())
    member = app.client("member")
    app.set_right("member", False)
    assert member.get(app.prefix).json()["state"] == "off"
    assert member.get(app.prefix).json()["reason"] == "account"
    before = len(immich.requests)
    refused = member.get(f"{app.prefix}/timeline")
    assert refused.status_code == 403 and code(refused) == "immich_not_allowed"
    app.set_right("member", True)
    assert member.get(app.prefix).json()["state"] == "connected"
    assert app.client("operator").put(f"{app.prefix}/admin", json={"allowed": False}).status_code == 200
    assert member.get(app.prefix).json()["reason"] == "server"
    off = member.get(f"{app.prefix}/timeline")
    assert off.status_code == 403 and code(off) == "immich_off"
    assert len(immich.requests) == before


def test_the_dialog_lists_only_what_the_app_takes_with_size_and_length(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    app.set_limit_mb(3)
    photo = _photo(size=2_000_000)
    video = Asset(taken="2026-11-21T10:00:00+00:00", type="VIDEO", duration="0:00:12.500000", original=b"\x00" * 64,
                  mime="video/mp4", name="CLIP.MP4")
    trashed = _photo(trashed=True)
    motion = Asset(taken="2026-11-19T10:00:00+00:00", type="VIDEO", visibility="hidden", original=b"\x00" * 8)
    _connect(app, immich, photo, video, trashed, motion)
    member = app.client("member")
    picker = member.get(app.prefix).json()["picker"]
    accepts = list(_config(app).accepts)
    assert picker["accepts"] == accepts and picker["limit"] == 3 * 1024 * 1024
    assert picker["forms"] == list(_config(app).forms) and picker["albums"] is True
    listed = member.get(f"{app.prefix}/timeline").json()["assets"]
    by_id = {entry["id"]: entry for entry in listed}
    assert trashed.id not in by_id and motion.id not in by_id
    assert by_id[photo.id]["kind"] == "image" and by_id[photo.id]["size"] == 2_000_000
    if "video" in accepts:
        assert by_id[video.id]["kind"] == "video" and by_id[video.id]["duration_ms"] == 12_500
        assert [entry["id"] for entry in listed] == [video.id, photo.id]
    else:
        assert video.id not in by_id


def test_the_search_word_travels_in_the_body_and_albums_and_new_ones_are_there(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    beach = _photo(about="Strand am Abend")
    other = _photo()
    key = _connect(app, immich, beach, other)
    immich.albums[key] = [("0b7d7c84-4c4e-4f3c-9a0e-8d0f7b1c2a3e", "Urlaub", [beach.id])]
    member = app.client("member")
    found = member.post(f"{app.prefix}/search", json={"q": "Strand"})
    assert found.status_code == 200 and [entry["id"] for entry in found.json()["assets"]] == [beach.id]
    assert all("Strand" not in seen.path + seen.query for seen in immich.requests)
    immich.smart = False
    plain = member.post(f"{app.prefix}/search", json={"q": "Strand"}).json()
    assert plain["mode"] == "metadata" and [entry["id"] for entry in plain["assets"]] == [beach.id]
    albums = member.get(f"{app.prefix}/albums").json()["albums"]
    assert albums == [{"id": "0b7d7c84-4c4e-4f3c-9a0e-8d0f7b1c2a3e", "name": "Urlaub", "count": 1, "cover": beach.id}]
    inside = member.get(f"{app.prefix}/albums/{albums[0]['id']}/assets").json()["assets"]
    assert [entry["id"] for entry in inside] == [beach.id]
    assert member.get(f"{app.prefix}/recent").status_code == 200


def test_small_pictures_come_through_the_app_and_are_pictures(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    photo = _photo()
    _connect(app, immich, photo)
    member = app.client("member")
    small = member.get(f"{app.prefix}/assets/{photo.id}/thumbnail")
    assert small.status_code == 200 and small.headers["content-type"] == "image/png"
    assert small.headers["x-content-type-options"] == "nosniff" and small.headers["cache-control"].startswith("private")
    immich.misbehave = lambda handler, path: path.endswith("/thumbnail") and (
        handler.send_bytes(200, b"<script>alert(1)</script>", "image/png") or True)  # type: ignore[attr-defined]
    bad = member.get(f"{app.prefix}/assets/{photo.id}/thumbnail")
    assert bad.status_code == 502 and code(bad) == "immich_unreadable"
    assert member.get(f"{app.prefix}/assets/not-an-id/thumbnail").status_code == 404


def test_a_photo_taken_is_kept_like_an_upload_of_the_person(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    photo = _photo()
    _connect(app, immich, photo)
    target = app.target("member")
    taken = app.client("member").post(f"{app.prefix}/assets/{photo.id}/take",
                                      json={"form": _config(app).forms[0], "target": target})
    assert taken.status_code in (200, 201), taken.text
    assert app.holds("member", target, taken.json())
    assert immich.calls(f"/api/assets/{photo.id}/original") + immich.calls(f"/api/assets/{photo.id}/thumbnail") >= 1


def test_a_file_taken_keeps_its_name_from_immich_never_immich_s_id(app: Any, immich: FakeImmich) -> None:
    """0.1.1: the file keeps Immich's original name (``originalFileName``), in the form preview or mail with the ending
    of what came (``IMG_1234.jpg``); a name that is only an id of Immich gives way to when it was taken."""
    _open(app, immich)
    named = _photo(name="IMG_1234.PNG")
    nameless = _photo()
    nameless.name = f"{nameless.id}.PNG"
    _connect(app, immich, named, nameless)
    timeline = app.client("member").get(f"{app.prefix}/timeline").json()["assets"]
    listed = {entry["id"]: entry["name"] for entry in timeline}
    assert listed == {named.id: "IMG_1234.PNG", nameless.id: "IMG_20261120_100000.PNG"}
    form = _config(app).forms[0]
    ending = {"original": ".PNG", "mail": ".jpg", "preview": ".png"}[form]
    for asset, stem in ((named, "IMG_1234"), (nameless, "IMG_20261120_100000")):
        target = app.target("member")
        taken = app.client("member").post(f"{app.prefix}/assets/{asset.id}/take", json={"form": form, "target": target})
        assert taken.status_code in (200, 201), taken.text
        kept = app.kept_name("member", target, taken.json())
        if kept is not None:
            assert kept == stem + ending
            assert asset.id not in kept and asset.id[:8] not in kept


def test_larger_than_the_limit_is_refused_before_anything_is_loaded(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    if "original" not in _config(app).forms:
        return
    app.set_limit_mb(1)
    large = _photo(size=5 * 1024 * 1024)
    _connect(app, immich, large)
    refused = app.client("member").post(f"{app.prefix}/assets/{large.id}/take",
                                        json={"form": "original", "target": app.target("member")})
    assert refused.status_code == 413 and code(refused) == "immich_over_limit"
    assert value(refused, "size") == 5 * 1024 * 1024 and value(refused, "limit") == 1024 * 1024
    assert immich.calls("/original") == 0


def test_a_place_the_person_may_not_keep_files_in_loads_nothing(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    photo = _photo()
    _connect(app, immich, photo)
    elsewhere = app.target("other")
    refused = app.client("member").post(f"{app.prefix}/assets/{photo.id}/take",
                                        json={"form": _config(app).forms[0], "target": elsewhere})
    assert 400 <= refused.status_code < 500
    assert immich.calls("/original") == 0 and immich.calls(f"/api/assets/{photo.id}/thumbnail") == 0


def test_what_the_app_does_not_take_is_refused(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    video = Asset(taken="2026-11-21T10:00:00+00:00", type="VIDEO", original=b"\x00" * 64, mime="video/mp4")
    photo = _photo()
    _connect(app, immich, video, photo)
    member = app.client("member")
    config = _config(app)
    if "video" not in config.accepts:
        refused = member.post(f"{app.prefix}/assets/{video.id}/take",
                              json={"form": config.forms[0], "target": app.target("member")})
        assert refused.status_code == 422 and code(refused) == "immich_kind_refused"
    unknown = next(form for form in ("original", "preview", "mail", "raw") if form not in config.forms)
    wrong = member.post(f"{app.prefix}/assets/{photo.id}/take", json={"form": unknown, "target": app.target("member")})
    assert wrong.status_code == 422 and code(wrong) == "immich_form_invalid"


def test_nobody_uses_the_connection_of_another_person(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    photo = _photo()
    _connect(app, immich, photo)
    other = app.client("other")
    assert other.get(app.prefix).json()["state"] == "none"
    for answer in (other.get(f"{app.prefix}/timeline"), other.get(f"{app.prefix}/assets/{photo.id}/thumbnail")):
        assert answer.status_code == 409 and code(answer) == "immich_not_connected"


def test_a_new_address_of_the_operator_never_gets_the_old_key(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    key = _connect(app, immich, _photo())
    second = FakeImmich()
    try:
        app.client("operator").put(f"{app.prefix}/admin", json={"address": second.address})
        member = app.client("member")
        state = member.get(app.prefix).json()
        assert state["state"] == "refused" and state["problem"] == "moved"
        moved = member.get(f"{app.prefix}/timeline")
        assert moved.status_code == 409 and code(moved) == "immich_not_connected"
        assert all(seen.key != key for seen in second.requests)
    finally:
        second.close()


def test_a_deleted_key_and_an_unreachable_immich_show_in_the_card(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    key = _connect(app, immich, _photo())
    member = app.client("member")
    immich.misbehave = lambda handler, path: path.startswith("/api/search") and (
        handler.send_json(401, {"message": "Invalid API key"}) or True)  # type: ignore[attr-defined]
    refused = member.get(f"{app.prefix}/timeline")
    assert refused.status_code == 422 and code(refused) == "immich_key_refused"
    state = member.get(app.prefix).json()
    assert state["state"] == "refused" and state["problem"] == "key_refused"
    immich.misbehave = None
    assert member.post(f"{app.prefix}/check").json()["state"] == "connected"
    immich.close()
    down = member.get(f"{app.prefix}/timeline")
    assert down.status_code == 502 and code(down) == "immich_unreachable"
    state = member.get(app.prefix).json()
    assert state["state"] == "unreachable" and state["stale_since"] and state["account"]
    assert key not in str(state)


def test_disconnect_forgets_the_key_and_keeps_what_was_taken(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    photo = _photo()
    _connect(app, immich, photo)
    member = app.client("member")
    target = app.target("member")
    taken = member.post(f"{app.prefix}/assets/{photo.id}/take", json={"form": _config(app).forms[0], "target": target})
    assert taken.status_code in (200, 201), taken.text
    gone = member.delete(app.prefix)
    assert gone.status_code == 200 and gone.json()["state"] == "none"
    assert app.stored_link("member") == ""
    assert app.holds("member", target, taken.json())


def test_the_iphone_apps_reach_the_same_routes_and_set_nothing_up(app: Any, immich: FakeImmich) -> None:
    if app.app_prefix is None:
        return
    _open(app, immich)
    photo = _photo()
    _connect(app, immich, photo)
    if app.hello:
        assert "immich" in app.device("member").get(app.hello).json()["features"]
    device = app.device("member")
    assert device.get(app.app_prefix).json()["state"] == "connected"
    listed = device.get(f"{app.app_prefix}/timeline")
    assert listed.status_code == 200 and listed.json()["assets"][0]["id"] == photo.id
    assert device.get(f"{app.app_prefix}/assets/{photo.id}/thumbnail").status_code == 200
    assert device.put(app.app_prefix, json={"key": made_key()}).status_code in (404, 405)
    assert device.get(f"{app.app_prefix}/admin").status_code in (404, 405)
    assert app.client("anonymous").get(app.app_prefix).status_code == 401


def test_people_only_where_the_app_has_them(app: Any, immich: FakeImmich) -> None:
    _open(app, immich)
    photo = _photo(people=("6c4b0f2e-2b8e-4f43-9d3a-0e5f1a2b3c4d",))
    key = _connect(app, immich, photo)
    immich.people[key] = [("6c4b0f2e-2b8e-4f43-9d3a-0e5f1a2b3c4d", "Anna Beispiel")]
    member = app.client("member")
    picker = member.get(app.prefix).json()["picker"]
    if not _config(app).people:
        assert picker["people"] is False
        refused = member.get(f"{app.prefix}/people")
        assert refused.status_code == 409 and code(refused) == "immich_no_people"
        return
    assert picker["people"] is True
    assert member.get(f"{app.prefix}/people").json()["people"] == [
        {"id": "6c4b0f2e-2b8e-4f43-9d3a-0e5f1a2b3c4d", "name": "Anna Beispiel"}]
    faces = member.get(f"{app.prefix}/assets/{photo.id}/faces").json()["faces"]
    assert faces[0]["x"] == 0.2 and faces[0]["name"] == "Anna Beispiel"
