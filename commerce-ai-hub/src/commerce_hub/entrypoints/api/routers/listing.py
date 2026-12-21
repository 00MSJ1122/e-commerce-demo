from fastapi import APIRouter, Query, Request

from commerce_hub.contracts.listing import Approval, Candidate, Edit, ListingInput
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.modules.analysis.application.listing import ListingService
from commerce_hub.modules.domain.listing import ListingGenerator, difference


def build_listing_router(c):
    router = APIRouter(prefix="/api/v1/listing", tags=["listing"])
    service = ListingService(c)

    def authorize(request):
        return require_session(request, c.auth, c.settings, write=request.method == "POST")

    @router.get("/drafts")
    def drafts(request: Request):
        return service.history(authorize(request))

    @router.post("/validate")
    def validate(request: Request, body: ListingInput):
        scope = authorize(request)
        scope.require_store(body.target.storeId)
        with c.db.uow() as s:
            service.actor(s, scope, "ANALYST")
        generator = ListingGenerator(body)
        return generator.validate(generator.render(generator.replay()))

    @router.post("/drafts")
    async def create(request: Request, body: ListingInput):
        result = await service.create(authorize(request), body, request.headers.get("Idempotency-Key", ""))
        authorize(request)
        return result

    @router.get("/drafts/{draft_id}")
    def read(
        request: Request,
        draft_id: str,
        version: int | None = Query(None, ge=1),
        compareTo: int | None = Query(None, ge=1),
    ):
        scope = authorize(request)
        result = service.read(scope, draft_id, version)
        if compareTo and "content" in result:
            before = service.read(scope, draft_id, compareTo)
            result["changes"] = difference(before["content"], result["content"])
        return result

    @router.post("/drafts/{draft_id}/revisions")
    async def edit(request: Request, draft_id: str, body: Edit):
        result = await service.edit(authorize(request), draft_id, body)
        authorize(request)
        return result

    @router.post("/drafts/{draft_id}/review")
    async def review(request: Request, draft_id: str, body: Candidate):
        result = await service.review(authorize(request), draft_id, body)
        authorize(request)
        return result

    @router.post("/drafts/{draft_id}/approval")
    def approve(request: Request, draft_id: str, body: Approval):
        return service.approve(authorize(request), draft_id, body)

    return router
