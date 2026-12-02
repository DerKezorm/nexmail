"""The routes of Immich, the same for the page and the iPhone apps (decision 9: mounted twice, under ``/api/immich``
with the browser's session and under ``/api/app/1/immich`` with the device's token; ``hello.features`` names
``immich``). Setting up (connecting, the operator's card) happens in the browser: the mount for the iPhone apps leaves
those routes out (``setup=False``).

``GET    <prefix>``                                  the person's card and what the dialog offers (``state``)
``PUT    <prefix>``                                  ``{"key"}``: connect, checked at once (setup)
``DELETE <prefix>``                                  disconnect; what was copied stays (setup)
``POST   <prefix>/check``                            ask Immich again with the kept key
``GET    <prefix>/timeline?until=&page=``            the whole collection, newest first
``GET    <prefix>/recent``                           uploaded lately, newest upload first
``GET    <prefix>/albums``                           the albums
``GET    <prefix>/albums/{album}/assets?page=``      the photos of one album
``POST   <prefix>/search``                           ``{"q", "page"}``: the word in the body, never in the address
``GET    <prefix>/people``                           the named people (only where the app has the tab)
``GET    <prefix>/people/{person}/assets?page=``     the photos of one person
``GET    <prefix>/people/{person}/thumbnail``        the face of a person
``GET    <prefix>/assets/{asset}/thumbnail``         the small picture of a photo or video
``GET    <prefix>/assets/{asset}/faces``             the faces on a photo (where the app has people)
``POST   <prefix>/assets/{asset}/take``              ``{"form", "target"}``: copy it into the app (``Store.take``)
``GET    <prefix>/admin``                            the operator's card (setup)
``PUT    <prefix>/admin``                            ``{"address"?, "allowed"?}``, a new address checked (setup)
``POST   <prefix>/admin/check``                      check the address again (setup)

Every route of a person uses only that person's own connection, read here from the app's store: nothing the page
sends names an Immich or a key. Refusals: ``{"detail": {"code", "message", …values}}`` with the module's codes, or the
app's own form through ``error``. The only part of the module that needs FastAPI."""


from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, create_model
from starlette.concurrency import run_in_threadpool

from . import admin, browse, client, fetch, link
from .errors import ImmichError

#: The name of the feature in the app's ``GET /api/app/1/hello`` (``features``).
FEATURE = "immich"
#: A small picture changes seldom; the browser keeps it a few minutes, for itself only.
THUMB_CACHE = "private, max-age=600"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KeyIn(_Strict):
    key: str = Field(max_length=link.KEY_MAX * 2)


class SearchIn(_Strict):
    q: str = Field(max_length=browse.SEARCH_WORD_MAX * 4)
    page: int = Field(default=1, ge=1, le=browse.PAGES_MAX)


class TakeIn(_Strict):
    form: str = Field(default="original", max_length=16)
    #: What the app needs to keep it (nexnotes: the note and the attachment's id); the module never looks inside.
    target: dict[str, Any] = Field(default_factory=dict, max_length=16)


class AdminIn(_Strict):
    address: str | None = Field(default=None, max_length=client.URL_MAX * 2)
    allowed: bool | None = None


#: The bodies an app may name otherwise in its description (``router(schema_names=…)``), as in teilen.
SCHEMAS = ("KeyIn", "SearchIn", "TakeIn", "AdminIn")
_models: dict[str, type[BaseModel]] = {}


def _named(model: type[BaseModel], target: str | None) -> type[BaseModel]:
    if not target or target == model.__name__:
        return model
    if target not in _models:
        place, _, name = target.rpartition(".")
        fields = {key: (info.annotation, info) for key, info in model.model_fields.items()}
        _models[target] = create_model(name, __module__=place or __name__, __base__=_Strict,  # type: ignore[call-overload]
                                       **fields)
    return _models[target]


def _refuse(code: str, message: str, status: int, values: dict[str, Any]) -> Exception:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **values})


def router(
    *,
    viewer: Callable[..., Any],
    store: Callable[..., Any],
    prefix: str = "/api/immich",
    setup: bool = True,
    error: Callable[[str, str, int, dict[str, Any]], Exception] | None = None,
    tags: list[str] | None = None,
    schema_names: dict[str, str] | None = None,
) -> APIRouter:
    """The routes. ``viewer``: the app's dependency for the asking account (``Viewer``, 401 without a session or
    device). ``store``: a dependency giving the app's ``Store`` over the request's session. ``setup``: with the routes
    to connect and the operator's (the browser's mount). ``error(code, message, status, values)``: the app's form of
    a refusal. ``schema_names``: the bodies' names in the app's description (by ``SCHEMAS``)."""
    names = dict(schema_names or {})
    unknown = sorted(set(names) - set(SCHEMAS))
    if unknown:
        raise ValueError(f"unknown schema: {', '.join(unknown)} (known: {', '.join(SCHEMAS)})")
    key_in = _named(KeyIn, names.get("KeyIn"))
    search_in = _named(SearchIn, names.get("SearchIn"))
    take_in = _named(TakeIn, names.get("TakeIn"))
    admin_in = _named(AdminIn, names.get("AdminIn"))
    refuse = error or _refuse
    routes = APIRouter(prefix=prefix, tags=tags or ["immich"])

    def refused(problem: ImmichError) -> Exception:
        return refuse(problem.code, problem.message, problem.status, dict(problem.values))

    Who = Annotated[Any, Depends(viewer)]
    Own = Annotated[Any, Depends(store)]
    Page = Annotated[int, Query(ge=1, le=browse.PAGES_MAX)]

    def picture(data: bytes, kind: str) -> Response:
        return Response(data, media_type=kind, headers={"Cache-Control": THUMB_CACHE, "Content-Disposition": "inline",
                                                        "X-Content-Type-Options": "nosniff"})

    @routes.get("", summary="The own connection to Immich and what the dialog offers")
    def read_state(who: Who, own: Own) -> dict[str, Any]:
        return link.state(own, who)

    if setup:

        @routes.put("", summary="Connect the own Immich with a key of one's own; checked at once")
        def put_key(body: key_in, who: Who, own: Own) -> dict[str, Any]:  # type: ignore[valid-type]
            try:
                return link.connect(own, who, body.key)  # type: ignore[attr-defined]
            except ImmichError as problem:
                raise refused(problem) from problem

        @routes.delete("", summary="Disconnect; what was copied from Immich stays")
        def delete_key(who: Who, own: Own) -> dict[str, Any]:
            return link.disconnect(own, who)

    @routes.post("/check", summary="Ask Immich again with the kept key")
    def post_check(who: Who, own: Own) -> dict[str, Any]:
        try:
            return link.check(own, who)
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.get("/timeline", summary="The whole collection, newest first, a page at a time")
    def read_timeline(who: Who, own: Own, page: Page = 1,
                      until: Annotated[str, Query(max_length=10)] = "") -> dict[str, Any]:
        try:
            return browse.timeline(link.usable(own, who), until=until, page=page, zone=own.time_zone(who.id) or "")
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.get("/recent", summary="What was uploaded to Immich lately, newest upload first")
    def read_recent(who: Who, own: Own) -> dict[str, Any]:
        try:
            return browse.recent(link.usable(own, who))
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.get("/albums", summary="The albums")
    def read_albums(who: Who, own: Own) -> dict[str, Any]:
        try:
            return browse.albums(link.usable(own, who))
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.get("/albums/{album}/assets", summary="The photos of one album, newest first")
    def read_album(album: str, who: Who, own: Own, page: Page = 1) -> dict[str, Any]:
        try:
            return browse.album_assets(link.usable(own, who), album, page=page)
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.post("/search", summary="Search Immich for a word; the word travels in the body")
    def post_search(body: search_in, who: Who, own: Own) -> dict[str, Any]:  # type: ignore[valid-type]
        try:
            return browse.search(link.usable(own, who), body.q, page=body.page)  # type: ignore[attr-defined]
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.get("/people", summary="The named people of Immich")
    def read_people(who: Who, own: Own) -> dict[str, Any]:
        try:
            return browse.people(link.usable(own, who))
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.get("/people/{person}/assets", summary="The photos of one person, newest first")
    def read_person(person: str, who: Who, own: Own, page: Page = 1) -> dict[str, Any]:
        try:
            return browse.person_assets(link.usable(own, who), person, page=page)
        except ImmichError as problem:
            raise refused(problem) from problem

    def _face(own: Any, who: Any, person: str) -> tuple[bytes, str]:
        return fetch.person_thumbnail(link.usable(own, who), person)

    @routes.get("/people/{person}/thumbnail", summary="The face of a person of Immich")
    async def read_face(person: str, who: Who, own: Own) -> Response:
        try:
            async with client.waiting(who.id):
                data, kind = await run_in_threadpool(_face, own, who, person)
        except ImmichError as problem:
            raise refused(problem) from problem
        return picture(data, kind)

    def _thumb(own: Any, who: Any, asset: str) -> tuple[bytes, str]:
        return fetch.thumbnail(link.usable(own, who), asset)

    @routes.get("/assets/{asset}/thumbnail", summary="The small picture of a photo or video")
    async def read_thumbnail(asset: str, who: Who, own: Own) -> Response:
        try:
            browse.check_id(asset)
            async with client.waiting(who.id):
                data, kind = await run_in_threadpool(_thumb, own, who, asset)
        except ImmichError as problem:
            raise refused(problem) from problem
        return picture(data, kind)

    @routes.get("/assets/{asset}/faces", summary="The faces Immich found on a photo")
    def read_faces(asset: str, who: Who, own: Own) -> dict[str, Any]:
        try:
            return fetch.faces(link.usable(own, who), asset)
        except ImmichError as problem:
            raise refused(problem) from problem

    @routes.post("/assets/{asset}/take", status_code=201, summary="Copy a photo or video into the app")
    def post_take(asset: str, body: take_in, who: Who, own: Own) -> dict[str, Any]:  # type: ignore[valid-type]
        try:
            return fetch.take(own, who, link.usable(own, who), asset, body.form, dict(body.target))  # type: ignore[attr-defined]
        except ImmichError as problem:
            raise refused(problem) from problem

    if setup:

        @routes.get("/admin", summary="The operator's card: allowed, the address, how many connected")
        def read_admin(who: Who, own: Own) -> dict[str, Any]:
            try:
                return admin.view(own, who)
            except ImmichError as problem:
                raise refused(problem) from problem

        @routes.put("/admin", summary="Allow Immich, and its one address; a new address is checked")
        def put_admin(body: admin_in, who: Who, own: Own) -> dict[str, Any]:  # type: ignore[valid-type]
            try:
                return admin.save(own, who, address=body.address, allowed=body.allowed)  # type: ignore[attr-defined]
            except ImmichError as problem:
                raise refused(problem) from problem

        @routes.post("/admin/check", summary="Check the address of Immich again")
        def post_admin_check(who: Who, own: Own) -> dict[str, Any]:
            try:
                return admin.recheck(own, who)
            except ImmichError as problem:
                raise refused(problem) from problem

    return routes
