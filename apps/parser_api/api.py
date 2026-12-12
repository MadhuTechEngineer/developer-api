from ninja import NinjaAPI

api = NinjaAPI(
    title="PDF Parser Developer API",
    version="1.0.0",
    description="Usage-metered async PDF extraction API supporting Auto, Rules, and Zones modes.",
)

@api.get("/health", tags=["System"])
def health_check(request):
    return {"status": "ok"}