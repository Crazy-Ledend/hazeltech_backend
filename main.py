"""
HazelTech Backend — FastAPI + MongoDB + Discord Webhooks
Run: uvicorn main:app --reload --port 8000
"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator
from typing import Optional
from datetime import datetime, timezone
import httpx, asyncio, time, os

_start_time: float = 0.0
from urllib.parse import quote_plus

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    from motor.motor_asyncio import AsyncIOMotorClient
    MONGO_ENABLED = True
except ImportError:
    MONGO_ENABLED = False
    print("⚠  motor not installed — pip install motor")


# MONGO_URI       = os.getenv("MONGO_URI", "mongodb://localhost:27017")
username        = quote_plus(os.getenv("MONGO_USERNAME"))
password        = quote_plus(os.getenv("MONGO_PASSWORD"))
MONGO_DB        = os.getenv("MONGO_DB", "hazeltech")
WEBHOOK_CONTACT = os.getenv("DISCORD_CONTACT_WEBHOOK", "")
WEBHOOK_APPLY   = os.getenv("DISCORD_APPLY_WEBHOOK", "")
RATE_LIMIT_S    = 30

MONGO_URI = f"mongodb+srv://{username}:{password}@cluster0.yxgjf1v.mongodb.net/?appName=Cluster0"

ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",")]

app = FastAPI(title="HazelTech API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["POST", "GET", "OPTIONS"],
    allow_headers=["*"],
)

db = None

@app.on_event("startup")
async def startup():
    global db, _start_time
    _start_time = time.time()
    if MONGO_ENABLED:
        try:
            client = AsyncIOMotorClient(MONGO_URI, serverSelectionTimeoutMS=3000)
            await client.server_info()
            db = client[MONGO_DB]
            print(f"✅ MongoDB connected → {MONGO_DB}")
        except Exception as e:
            print(f"⚠  MongoDB unavailable: {e}")
    if not WEBHOOK_CONTACT:
        print("⚠  DISCORD_CONTACT_WEBHOOK not set")
    if not WEBHOOK_APPLY:
        print("⚠  DISCORD_APPLY_WEBHOOK not set")
    asyncio.create_task(_self_ping_loop())


# ── Self-ping keep-alive (prevents Render free tier sleeping) ─────
SELF_PING_INTERVAL = 14 * 60  # 14 minutes

async def _self_ping_loop():
    """Pings own /ping endpoint every 14 min to keep Render awake."""
    host = os.getenv("SELF_PING_URL", "")  # e.g. https://hazeltech.onrender.com
    if not host:
        print("ℹ  SELF_PING_URL not set — self-ping keep-alive disabled")
        return
    url = host.rstrip("/") + "/ping"
    print(f"✅ Self-ping keep-alive active → {url} every {SELF_PING_INTERVAL // 60} min")
    while True:
        await asyncio.sleep(SELF_PING_INTERVAL)
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                await c.get(url)
        except Exception as e:
            print(f"⚠  Self-ping failed: {e}")

# ── Rate limiter ─────────────────────────────────────────────────
_rates: dict[str, float] = {}

def rate_ok(ip: str, endpoint: str) -> bool:
    key = f"{ip}:{endpoint}"
    if time.time() - _rates.get(key, 0) < RATE_LIMIT_S:
        return False
    _rates[key] = time.time()
    return True

def client_ip(req: Request) -> str:
    fwd = req.headers.get("X-Forwarded-For")
    return fwd.split(",")[0].strip() if fwd else (req.client.host if req.client else "unknown")

# ── Discord helper ────────────────────────────────────────────────
async def send_embed(url: str, embed: dict):
    if not url:
        return
    async with httpx.AsyncClient(timeout=8) as c:
        try:
            r = await c.post(url, json={"embeds": [embed]})
            r.raise_for_status()
        except Exception as e:
            print(f"⚠  Discord error: {e}")

def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()

def fv(v: Optional[str], n: int = 1024) -> str:
    return (v or "").strip()[:n] or "N/A"

# ── Schemas ───────────────────────────────────────────────────────
class ContactIn(BaseModel):
    name: str
    contact: str
    project_type: str
    description: str
    budget: Optional[str] = None

    @field_validator("name", "contact", "project_type", "description")
    @classmethod
    def nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v: raise ValueError("cannot be empty")
        if len(v) > 2000: raise ValueError("too long")
        return v

class ApplyIn(BaseModel):
    name: str
    contact: str
    skills: str
    experience: str
    portfolio: Optional[str] = None
    reason: str

    @field_validator("name", "contact", "skills", "experience", "reason")
    @classmethod
    def nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v: raise ValueError("cannot be empty")
        if len(v) > 2000: raise ValueError("too long")
        return v

# ── Routes ────────────────────────────────────────────────────────
@app.get("/")
async def root():
    return {"status": "ok", "service": "HazelTech API"}


@app.get("/ping")
async def ping():
    """Lightweight UptimeRobot target — always responds if the server is alive."""
    return {"pong": True}


@app.get("/health")
async def health():
    uptime_s = round(time.time() - _start_time) if _start_time else None
    return {
        "status":           "ok",
        "mongo":            db is not None,
        "contact_webhook":  bool(WEBHOOK_CONTACT),
        "apply_webhook":    bool(WEBHOOK_APPLY),
        "uptime_seconds":   uptime_s,
        "timestamp":        utcnow(),
    }

@app.post("/contact", status_code=201)
async def contact(payload: ContactIn, req: Request):
    ip = client_ip(req)
    if not rate_ok(ip, "contact"):
        raise HTTPException(429, "Rate limited. Wait 30 seconds.")

    doc = {**payload.model_dump(), "ip": ip, "created_at": utcnow()}
    if db is not None:
        await db["contacts"].insert_one(doc)

    embed = {
        "title": "📩 New Client Request",
        "color": 0xC8853A,
        "timestamp": utcnow(),
        "footer": {"text": "HazelTech Contact Form"},
        "fields": [
            {"name": "Name",         "value": fv(payload.name),         "inline": True},
            {"name": "Contact",      "value": fv(payload.contact),      "inline": True},
            {"name": "Project Type", "value": fv(payload.project_type), "inline": True},
            {"name": "Budget",       "value": fv(payload.budget) if payload.budget else "Not specified", "inline": True},
            {"name": "Description",  "value": fv(payload.description),  "inline": False},
        ],
    }
    asyncio.create_task(send_embed(WEBHOOK_CONTACT, embed))
    return {"message": "Submitted successfully"}

@app.post("/apply", status_code=201)
async def apply(payload: ApplyIn, req: Request):
    ip = client_ip(req)
    if not rate_ok(ip, "apply"):
        raise HTTPException(429, "Rate limited. Wait 30 seconds.")

    doc = {**payload.model_dump(), "ip": ip, "created_at": utcnow()}
    if db is not None:
        await db["applications"].insert_one(doc)

    embed = {
        "title": "🧑‍💻 New Developer Application",
        "color": 0xA855F7,
        "timestamp": utcnow(),
        "footer": {"text": "HazelTech Apply Form"},
        "fields": [
            {"name": "Name",        "value": fv(payload.name),       "inline": True},
            {"name": "Contact",     "value": fv(payload.contact),    "inline": True},
            {"name": "Skills",      "value": fv(payload.skills),     "inline": False},
            {"name": "Experience",  "value": fv(payload.experience, 512), "inline": False},
            {"name": "Portfolio",   "value": fv(payload.portfolio) if payload.portfolio else "Not provided", "inline": False},
            {"name": "Why HazelTech?", "value": fv(payload.reason, 512), "inline": False},
        ],
    }
    asyncio.create_task(send_embed(WEBHOOK_APPLY, embed))
    return {"message": "Application submitted successfully"}
