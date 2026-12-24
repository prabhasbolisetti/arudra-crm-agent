
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings

# API routers
from app.api.whatsapp_webhook import router as whatsapp_router
from app.api.admin import router as admin_router

from app.queue.redis import create_redis_pool
from app.services.whatsapp_service import close_client


logger = logging.getLogger(__name__)


# ==================================================
# STARTUP AND SHUTDOWN
# ==================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Redis connection used by the webhook to queue AI jobs.
    app.state.redis = await create_redis_pool()

    try:
        yield
    finally:
        await app.state.redis.aclose()
        await close_client()


# ==================================================
# FASTAPI APPLICATION
# ==================================================

app = FastAPI(
    title=settings.APP_NAME,
    description="AI Sales Assistant and CRM for Arudra Mobiles",
    version="1.0.0",
    lifespan=lifespan,
)


# ==================================================
# CORS CONFIGURATION
# ==================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # The Excel download reads its file name from this header.
    expose_headers=["Content-Disposition"],
)


# ==================================================
# REGISTER API ROUTERS
# ==================================================

# Admin dashboard APIs
app.include_router(admin_router)

# WhatsApp webhook
app.include_router(whatsapp_router)


# ==================================================
# ROOT ENDPOINT
# ==================================================

@app.get("/")
async def root():
    return {
        "application": settings.APP_NAME,
        "status": "running",
    }


# ==================================================
# HEALTH CHECK
# ==================================================

@app.get("/health")
async def health():
    try:
        await app.state.redis.ping()
    except Exception:
        logger.exception("Redis health check failed")

        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "service": "Arudra CRM Agent",
                "redis": "unavailable",
            },
        )

    return {
        "status": "healthy",
        "service": "Arudra CRM Agent",
        "redis": "ok",
    }

