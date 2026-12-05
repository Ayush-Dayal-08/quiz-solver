"""
â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
  app.py â€” FastAPI Server (Code Vault + Command Relay)
  
  Lightweight server that:
  â€¢ Stores automation code securely
  â€¢ Serves code to authenticated clients
  â€¢ Relays commands to client via WebSocket
  â€¢ Receives live status updates
  â€¢ Provides web dashboard for monitoring
  â€¢ Enforces one-client-at-a-time
â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
"""

import io
import os
import sys
import json
import zipfile
import asyncio
import logging
import secrets
from pathlib import Path
from datetime import datetime

import jwt
import razorpay
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Request, Depends
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

# Add project root to path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pydantic import BaseModel
from server.models import TaskCreate, TaskStatus, WSMessage, StatusUpdate, PoolTier, GlobalConfig
from server.auth import AuthManager
from server.task_manager import TaskManager
from server.config_manager import ConfigManager
from server.user_db import UserDB
from server.payment_db import PaymentDB
from server.ticket_db import TicketDB
from server.pool_manager import PoolManager

# â”€â”€â”€ Setup â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("server")

app = FastAPI(
    title="Quiz Solver Server",
    description="Code Vault + Command Relay for Quiz Solver",
    version="1.0.0",
)

# Allow the website to call the API from browsers (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Tighten to your domain after deployment
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# State
config = ConfigManager()
user_db = UserDB()
payment_db = PaymentDB()
ticket_db = TicketDB()
pool_manager = PoolManager(config)
auth = AuthManager()
tasks = TaskManager()
dashboard_ws_clients: list[WebSocket] = []  # Dashboard viewers (browser)

# â”€â”€â”€ Security (Admin Panel) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

security = HTTPBasic()

def verify_admin(credentials: HTTPBasicCredentials = Depends(security)):
    """Basic Auth for all admin pages and endpoints."""
    correct_username = secrets.compare_digest(credentials.username, "admin")
    correct_password = secrets.compare_digest(credentials.password, "datayal.1")
    if not (correct_username and correct_password):
        raise HTTPException(
            status_code=401,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username

# â”€â”€â”€ Static Files â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  WEB PANELS
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

@app.get("/", response_class=HTMLResponse)
async def root_panel():
    """Serve the main marketing website (index.html)."""
    html_path = STATIC_DIR / "index.html"
    if html_path.exists():
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>Quiz Solver Server</h1><p>index.html not found in static dir.</p>")

@app.get("/admin", response_class=HTMLResponse)
async def admin_panel(username: str = Depends(verify_admin)):
    """Admin Panel â€” API key management, metrics, monitoring."""
    html_path = STATIC_DIR / "admin.html"
    if html_path.exists():
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>Admin panel not found</h1>", status_code=404)

# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  AUTHENTICATION
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•





# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  AUTH ENDPOINTS
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

# âš  Change this secret in production â€” keep it out of source control
JWT_SECRET = "quiz-solver-jwt-secret-change-in-prod"

@app.post("/api/auth/google")
async def verify_google_token(request: Request):
    """Verifies Google Sign-In token and enforces @amityonline.com domain."""
    body = await request.json()
    token = body.get("token")
    referred_by = body.get("referred_by")

    if not token:
        raise HTTPException(status_code=400, detail="No token provided")

    try:
        # Verify the Google ID token (no audience check â€” add CLIENT_ID in prod)
        idinfo = google_id_token.verify_oauth2_token(
            token, google_requests.Request()
        )

        email = idinfo.get("email", "")
        hd = idinfo.get("hd", "")  # Hosted domain (only present for GSuite accounts)
        name = idinfo.get("name", "")
        picture = idinfo.get("picture", "")

        # Enforce domain restriction â€” also check email suffix as fallback
        allowed_domain = config.get_config().allowed_domain
        email_domain = email.split("@")[-1] if "@" in email else ""
        if allowed_domain and hd != allowed_domain and email_domain != allowed_domain:
            raise HTTPException(
                status_code=403,
                detail=f"Access restricted to @{allowed_domain} accounts only."
            )

        # Create or get user in our DB
        user, is_new = user_db.create_or_get_user(email, name, picture, referred_by)
        
        # Give rewards if this was a brand new user who used a referral code
        if is_new and user.referred_by:
            referrer = user_db.get_user_by_referral_code(user.referred_by)
            if referrer:
                check_referral_milestones(referrer.email)
        
        # Get referral stats for the logged in user
        ref_stats = user_db.get_referral_stats(email)

        # Issue a JWT session token
        session_token = jwt.encode({"email": email}, JWT_SECRET, algorithm="HS256")

        return {
            "status": "ok",
            "user": {
                "email": user.email,
                "name": user.name,
                "picture_url": user.picture_url,
                "referral_code": user.referral_code,
                "total_referrals": ref_stats["total_referrals"],
                "rewards_earned": ref_stats["rewards_earned"],
            },
            "token": session_token,
        }
    except HTTPException:
        raise  # Don't swallow our own 403
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Google token verification failed: {e}")

@app.post("/api/validate-key")
async def validate_key(request: Request):
    """
    Validate an API key WITHOUT occupying the client slot.
    Used by the web client panel to check key before showing dashboard.
    """
    body = await request.json()
    api_key = body.get("api_key", "")

    if auth.validate_key(api_key):
        return {"status": "ok", "name": auth.get_key_name(api_key)}
    raise HTTPException(status_code=403, detail="Invalid or revoked API key")


@app.post("/api/auth")
async def authenticate(request: Request):
    """Client WORKER authenticates (occupies the connection slot)."""
    body = await request.json()
    api_key = body.get("api_key", "")
    hostname = body.get("hostname", "")
    ip = request.client.host if request.client else ""

    ok, message, session_token = auth.try_connect(api_key, ip=ip, hostname=hostname)
    if not ok:
        raise HTTPException(status_code=403, detail=message)

    return {"status": "ok", "message": message, "session_token": session_token}



@app.post("/api/disconnect")
async def disconnect(request: Request):
    """Client disconnects gracefully."""
    auth.disconnect()
    return {"status": "ok", "message": "Disconnected"}


@app.get("/api/identity")
async def server_identity():
    """Public endpoint â€” client verifies it's talking to the real server."""
    return auth.get_server_identity()


# â”€â”€â”€ Version Management â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

# Update these when you release a new .exe build
CURRENT_VERSION = "1.0.0"      # Latest available version
MIN_VERSION = "1.0.0"          # Minimum version allowed to connect
DOWNLOAD_URL = ""              # URL where students download the new .exe


@app.get("/api/version")
async def check_version(client_version: str = Query(default="")):
    """
    Client version check.
    Returns update info so the client can enforce minimum version.
    """
    response = {
        "current_version": CURRENT_VERSION,
        "min_version": MIN_VERSION,
        "download_url": DOWNLOAD_URL,
    }

    if client_version:
        from packaging.version import Version, InvalidVersion
        try:
            cv = Version(client_version)
            mv = Version(MIN_VERSION)
            lv = Version(CURRENT_VERSION)

            if cv < mv:
                response["status"] = "update_required"
                response["message"] = (
                    f"Your version ({client_version}) is too old. "
                    f"Minimum required: {MIN_VERSION}. Please download the latest version."
                )
            elif cv < lv:
                response["status"] = "update_available"
                response["message"] = (
                    f"A newer version ({CURRENT_VERSION}) is available. "
                    f"You're running {client_version}."
                )
            else:
                response["status"] = "up_to_date"
                response["message"] = "You're running the latest version."
        except InvalidVersion:
            response["status"] = "unknown"
            response["message"] = "Could not parse version."
    else:
        response["status"] = "no_version"

    return response



# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  API KEY MANAGEMENT (Admin)
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

@app.get("/api/keys")
async def list_keys(admin: str = Depends(verify_admin)):
    """List all API keys (admin only)."""
    return auth.list_keys()


@app.post("/api/keys/create")
async def create_key(request: Request, admin: str = Depends(verify_admin)):
    """Create a new API key (admin only)."""
    body = await request.json()
    name = body.get("name", "client")
    time_limit = int(body.get("time_limit_minutes", 45))
    key = auth.create_key(name, time_limit_minutes=time_limit)
    return {"key": key.key, "name": key.name, "message": f"API key '{name}' created"}


@app.delete("/api/keys/{key}")
async def delete_key(key: str, admin: str = Depends(verify_admin)):
    """Delete an API key (admin only)."""
    if auth.delete_key(key):
        return {"status": "ok"}
    raise HTTPException(status_code=404, detail="Key not found")


async def verify_user_token(request: Request) -> str:
    """FastAPI dependency: validates Bearer JWT and returns the user's email."""
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = auth_header.split(" ", 1)[1]
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        email = payload.get("email")
        if not email:
            raise HTTPException(status_code=401, detail="Token missing email claim")
        return email
    except jwt.PyJWTError as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")

@app.post("/api/keys/generate-free")
async def generate_free_key(email: str = Depends(verify_user_token)):
    pool_cfg = config.get_config().pools.get("free")
    if not pool_cfg:
        raise HTTPException(status_code=500, detail="Free pool configuration not found")
        
    can_generate, remaining_hours = user_db.can_generate_free_key(email, pool_cfg.cooldown_hours)
    if not can_generate:
        hrs = int(remaining_hours)
        mins = int((remaining_hours - hrs) * 60)
        time_str = f"{hrs}h {mins}m" if hrs > 0 else f"{mins}m"
        raise HTTPException(status_code=429, detail=f"Cooldown active. Please wait {time_str} before generating another free key.")
        
    key = auth.create_key(
        name=f"free-{email}",
        tier=PoolTier.FREE,
        owner_email=email,
        shareable=False,
        time_limit_minutes=pool_cfg.time_limit_minutes
    )
    user_db.update_last_free_key(email)
    
    referrer = user_db.get_referrer(email)
    if referrer:
        user_db.increment_referral_count(referrer.email, "free")
        
    return {"key": key.key, "name": key.name, "message": "Free key generated successfully."}

# For demo purposes, we'll use placeholder keys. In production, these should be env vars.
import os
RZP_KEY_ID = os.environ.get("RZP_KEY_ID", "rzp_test_TSnZtlrdRVyNhZ")
RZP_KEY_SECRET = os.environ.get("RZP_KEY_SECRET", "QjsknVxVkQ50Xv5tZU30o13a")
rzp_client = razorpay.Client(auth=(RZP_KEY_ID, RZP_KEY_SECRET))


@app.get("/api/config")
async def get_public_config():
    return {
        "rzp_key_id": RZP_KEY_ID
    }

@app.post("/api/payment/create-order")

async def create_razorpay_order(request: Request, email: str = Depends(verify_user_token)):
    body = await request.json()
    tier_str = body.get("tier", "vip") # vip, private, ghost, or squad
    insurance = body.get("insurance", False)
    
    cfg = config.get_config()
    
    # Calculate price
    price = 0
    tier = None
    count = 1
    
    if tier_str == "squad":
        tier = PoolTier.VIP
        count = cfg.squad_pack_size
        base_price = cfg.pools["vip"].price_inr * count
        price = int(base_price * (1 - (cfg.squad_pack_discount_percent / 100)))
    else:
        try:
            tier = PoolTier(tier_str)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid tier")
        pool_cfg = cfg.pools.get(tier.value)
        if not pool_cfg:
            raise HTTPException(status_code=400, detail="Tier not found")
        price = pool_cfg.price_inr

        # Surge pricing?
        if cfg.surge_enabled:
            now_hour = datetime.now().hour
            if cfg.surge_start_hour <= now_hour < cfg.surge_end_hour:
                price = int(price * cfg.surge_multiplier)
                
    if insurance:
         # Use the first pool's insurance price (or a global one)
         price += cfg.pools["vip"].insurance_price_inr * count
         
    # Create Razorpay order
    # Note: price is in paise (multiply by 100)
    
    # Create Razorpay order
    # Note: price is in paise (multiply by 100)
    order_data = {
        "amount": price * 100, 
        "currency": "INR",
        "notes": {
            "email": email,
            "tier": tier.value,
            "count": str(count),
            "insurance": "yes" if insurance else "no"
        }
    }
    
    try:
         order = rzp_client.order.create(data=order_data)
         return {"status": "ok", "order_id": order["id"], "amount": price}
    except Exception as e:
         raise HTTPException(status_code=500, detail=str(e))


def check_referral_milestones(referrer_email: str):
    referrer = user_db.get_user(referrer_email)
    if not referrer: return
    
    ref_stats = user_db.get_referral_stats(referrer.email)
    total_refs = ref_stats["total_referrals"]
    
    # New logic: 3 signups = 1 VIP key. 10 signups = 1 Private key.
    # Note: Because this runs every time someone signs up or buys, we grant a key for EVERY 3 signups.
    
    # For every 3 signups, grant a VIP key
    vip_milestones = total_refs // 3
    for i in range(vip_milestones):
        reward_id = f"rew-vip-signup-{referrer_email}-{i}"
        if reward_id not in referrer.rewards_earned:
             auth.create_key(name=f"Referral-Reward-VIP", tier=PoolTier.VIP, owner_email=referrer_email, shareable=False)
             user_db.add_reward(referrer_email, reward_id)
             
    # For every 10 signups, grant a Private key
    private_milestones = total_refs // 10
    for i in range(private_milestones):
        reward_id = f"rew-priv-signup-{referrer_email}-{i}"
        if reward_id not in referrer.rewards_earned:
             auth.create_key(name=f"Referral-Reward-Private", tier=PoolTier.PRIVATE, owner_email=referrer_email, shareable=False)
             user_db.add_reward(referrer_email, reward_id)


@app.post("/api/payment/verify")
async def verify_razorpay_payment(request: Request, email: str = Depends(verify_user_token)):
    body = await request.json()
    rzp_payment_id = body.get("razorpay_payment_id")
    rzp_order_id = body.get("razorpay_order_id")
    rzp_signature = body.get("razorpay_signature")
    
    tier_str = body.get("tier", "vip")
    count = int(body.get("count", 1))

    # Verify signature
    try:
        rzp_client.utility.verify_payment_signature({
            'razorpay_order_id': rzp_order_id,
            'razorpay_payment_id': rzp_payment_id,
            'razorpay_signature': rzp_signature
        })
    except Exception as e:
        raise HTTPException(status_code=400, detail="Payment verification failed")

    # If successful, issue keys
    actual_tier_str = "vip" if tier_str == "squad" else tier_str
    tier = PoolTier(actual_tier_str)
    pool_cfg = config.get_config().pools.get(tier.value)
    time_limit = pool_cfg.time_limit_minutes if pool_cfg else 60
    
    # Extract amount from order (we don't have it directly from the webhook in this simple form)
    # Just approximate it or use the backend pool logic
    insurance = body.get("insurance", False)
    price = pool_cfg.price_inr if pool_cfg else 0
    if insurance and pool_cfg:
        price += pool_cfg.insurance_price_inr
    price = price * count
    
    payment_db.record_payment(
        payment_id=rzp_payment_id,
        order_id=rzp_order_id,
        email=email,
        tier=tier_str,
        amount=price
    )
    
    generated_keys = []
    for _ in range(count):
        key = auth.create_key(
            name=f"{tier.value}-{email}",
            tier=tier,
            owner_email=email,
            shareable=True,
            time_limit_minutes=time_limit
        )
        generated_keys.append(key.key)
        
    return {"status": "success", "keys": generated_keys}


@app.get("/api/user/payments")
async def get_user_payments(email: str = Depends(verify_user_token)):
    return {"payments": payment_db.get_user_payments(email)}

@app.get("/api/user/tickets")
async def get_user_tickets(email: str = Depends(verify_user_token)):
    return {"tickets": ticket_db.get_user_tickets(email)}

class TicketRequest(BaseModel):
    message: str

@app.post("/api/user/tickets")
async def create_ticket(req: TicketRequest, email: str = Depends(verify_user_token)):
    ticket = ticket_db.create_ticket(email, req.message)
    return {"status": "success", "ticket": ticket}

@app.get("/api/admin/payments")
async def admin_get_payments(admin: str = Depends(verify_admin)):
    return {"payments": payment_db.get_all_payments()}

@app.get("/api/admin/tickets")
async def admin_get_tickets(admin: str = Depends(verify_admin)):
    return {"tickets": ticket_db.get_all_tickets()}

class TicketSolveRequest(BaseModel):
    reply: str

@app.post("/api/admin/tickets/{ticket_id}/solve")
async def admin_solve_ticket(ticket_id: str, req: TicketSolveRequest, admin: str = Depends(verify_admin)):
    success = ticket_db.solve_ticket(ticket_id, req.reply)
    if not success:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return {"status": "success"}

@app.post("/api/webhook/razorpay")
async def razorpay_webhook(request: Request):
    """Webhook triggered by Razorpay on successful payment."""
    # In production, verify webhook signature using rzp_client.utility.verify_webhook_signature
    body = await request.json()
    
    try:
        # Extract notes from payload
        # Payload structure depends on razorpay webhook format (payment.captured)
        # Mocking for prototype:
        notes = body.get("payload", {}).get("payment", {}).get("entity", {}).get("notes", {})
        
        email = notes.get("email")
        tier_str = notes.get("tier")
        count = int(notes.get("count", 1))
        
        if not email or not tier_str:
            return {"status": "ignored"}
            
        tier = PoolTier(tier_str)
        pool_cfg = config.get_config().pools.get(tier.value)
        
        generated_keys = []
        for _ in range(count):
            key = auth.create_key(
                name=f"{tier.value}-{email}",
                tier=tier,
                owner_email=email,
                shareable=True, # Purchased keys are shareable!
                time_limit_minutes=pool_cfg.time_limit_minutes
            )
            generated_keys.append(key.key)
            
        # Referral tracking
        referrer = user_db.get_referrer(email)
        if referrer:
             for _ in range(count):
                 user_db.increment_referral_count(referrer.email, tier.value)
                 # Check for milestones and issue rewards
                 check_referral_milestones(referrer.email)
                 
        return {"status": "ok", "keys": generated_keys}
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return {"status": "error"}

@app.post("/api/keys/share")
async def share_key(request: Request, email: str = Depends(verify_user_token)):
    body = await request.json()
    key_to_share = body.get("api_key")
    target_email = body.get("target_email")
    
    if not key_to_share or not target_email:
        raise HTTPException(status_code=400, detail="api_key and target_email required")
        
    key_info = auth.api_keys.get(key_to_share)
    if not key_info:
        raise HTTPException(status_code=404, detail="Key not found")
        
    if key_info.owner_email != email:
        raise HTTPException(status_code=403, detail="You do not own this key")
        
    if not getattr(key_info, "shareable", False):
        raise HTTPException(status_code=403, detail="This key is locked and cannot be shared. Only purchased keys can be shared.")
        
    # Transfer ownership
    key_info.owner_email = target_email
    auth._save_keys()
    
    return {"status": "ok", "message": f"Key successfully transferred to {target_email}"}


@app.get("/api/user/keys")
async def get_my_keys(request: Request):
    """Get keys owned by the currently authenticated user."""
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    token = auth_header.split(" ")[1]
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        user_email = payload.get("email")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid session token")
    
    # Find all keys owned by this user
    user_keys = []
    for k in auth.api_keys.values():
        if k.owner_email == user_email:
            user_keys.append({
                "key": k.key,
                "tier": k.tier.value if k.tier else "unknown",
                "status": "ACTIVE" if k.active else "REVOKED",
                "created_at": k.created_at.isoformat()
            })
    return {"keys": user_keys}

@app.get("/api/admin/analytics")
async def get_analytics(admin: str = Depends(verify_admin)):
    """Phase 9 Analytics: Course trends, queue health, task performance, and revenue."""
    all_tasks = tasks.get_all_tasks()
    
    # Course trends
    courses = {}
    for t in all_tasks:
        courses[t.course_code] = courses.get(t.course_code, 0) + 1
    trending = [{"course": k, "count": v} for k, v in sorted(courses.items(), key=lambda x: x[1], reverse=True)[:5]]
    
    # Task performance
    completed = [t for t in all_tasks if t.status == TaskStatus.COMPLETED]
    failed = [t for t in all_tasks if t.status == TaskStatus.FAILED]
    pass_rate = 0
    if (len(completed) + len(failed)) > 0:
        pass_rate = int((len(completed) / (len(completed) + len(failed))) * 100)
        
    # Queue Health (current waiting in all pools)
    queue_health = {k: len(v) for k, v in pool_manager.queues.items()}
    
    # Est Revenue calculation (dummy logic for POC based on active keys)
    revenue = sum(
        config.get_config().pools.get(k.tier.value).price_inr 
        for k in auth.api_keys.values() 
        if k.tier and config.get_config().pools.get(k.tier.value)
    )

    return {
        "trending_courses": trending,
        "pass_rate": pass_rate,
        "total_completed": len(completed),
        "queue_health": queue_health,
        "est_revenue_inr": revenue
    }

@app.get("/api/admin/config")
async def get_admin_config(admin: str = Depends(verify_admin)):
    return config.get_config().model_dump()

@app.post("/api/admin/config")
async def update_admin_config(request: Request, admin: str = Depends(verify_admin)):
    body = await request.json()
    try:
        new_config = GlobalConfig(**body)
        with config._lock:
            config.config = new_config
            config.save()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok"}

@app.get("/api/pricing")
async def get_public_pricing():
    return config.get_config().model_dump()



# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  CODE DELIVERY (Code Vault â€” Protected)
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

# Files that must NEVER be sent to clients
SENSITIVE_FILES = {"credentials.yaml", "api_keys.json"}


@app.get("/api/code")
async def download_code():
    """
    Client downloads the automation code as a zip file.
    Security:
      - credentials.yaml is NEVER included (clients use their own)
      - Only non-sensitive configs are sent
      - Code protection: use PyInstaller for .exe distribution (future)
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        # Add src/ files
        src_dir = PROJECT_ROOT / "src"
        for py_file in src_dir.glob("*.py"):
            zf.write(py_file, f"src/{py_file.name}")

        # Add config/ files — EXCLUDE sensitive files
        config_dir = PROJECT_ROOT / "config"
        if config_dir.exists():
            for file in config_dir.glob("*.yaml"):
                if file.name not in SENSITIVE_FILES:
                    zf.write(file, f"config/{file.name}")

        # Add a TEMPLATE credentials file (empty, for client to fill)
        zf.writestr("config/credentials.yaml", CREDENTIALS_TEMPLATE)

        # Add requirements.txt
        req_file = PROJECT_ROOT / "requirements.txt"
        if req_file.exists():
            zf.write(req_file, "requirements.txt")

    buffer.seek(0)
    logger.info(f"Code package served ({buffer.getbuffer().nbytes:,} bytes)")

    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=quiz-solver-code.zip"},
    )

@app.get("/api/download")
async def download_exe():
    """
    Download the compiled Quiz Solver .exe for end users.
    No authentication required — this is a public download.
    """
    exe_path = PROJECT_ROOT / "dist" / "quiz-solver.exe"
    if not exe_path.exists():
        raise HTTPException(status_code=404, detail="quiz-solver.exe not found on server. Contact admin.")
    
    from fastapi.responses import FileResponse
    return FileResponse(
        path=str(exe_path),
        filename="quiz-solver.exe",
        media_type="application/octet-stream",
    )


CREDENTIALS_TEMPLATE = """# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  Credentials â€” YOUR account (stays on YOUR PC only)
#  âš  This file is NEVER sent to the server!
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

quiz:
  username: ""       # Your Moodle/AMIGO username
  password: ""       # Your password
  login_url: "https://amigo.amityonline.com/my/"

gemini:
  email: ""          # Your Google email
  password: ""       # Your Google password
"""


@app.get("/api/config")
async def get_config(api_key: str = Query(...)):
    """Serve non-sensitive config files to client."""
    if not auth.validate_key(api_key):
        raise HTTPException(status_code=403, detail="Invalid API key")

    config_dir = PROJECT_ROOT / "config"
    config_data = {}
    for file in config_dir.glob("*.yaml"):
        if file.name not in SENSITIVE_FILES:
            config_data[file.name] = file.read_text(encoding="utf-8")

    return config_data


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  TASK MANAGEMENT
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•


# --- USER DASHBOARD TASK MANAGEMENT ---

def get_user_from_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    token = auth_header.split(" ")[1]
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return payload.get("email")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid session token")

def verify_user_owns_key(user_email: str, api_key: str):
    key_info = auth.api_keys.get(api_key)
    if not key_info:
        raise HTTPException(status_code=404, detail="Key not found")
    if key_info.owner_email != user_email:
        raise HTTPException(status_code=403, detail="You do not own this key")
    if not key_info.active:
        raise HTTPException(status_code=403, detail="Key is revoked or inactive")

@app.post("/api/user/task")
async def create_user_task(req: TaskCreate, request: Request):
    user_email = get_user_from_token(request)
    if not req.api_key:
        raise HTTPException(status_code=400, detail="api_key is required")
    verify_user_owns_key(user_email, req.api_key)
    
    task = tasks.create_task(req)

    if auth._active_ws:
        asyncio.create_task(auth._active_ws.send_json({
            "type": "command",
            "data": {
                "action": "new_task",
                "task": task.model_dump(mode="json")
            }
        }))

    # Notify admin dashboards
    for ws in dashboard_ws_clients:
        try:
            asyncio.create_task(ws.send_json({
                "type": "task_updated",
                "data": task.model_dump(mode="json")
            }))
        except:
            pass

    return task.model_dump(mode="json")

@app.get("/api/user/tasks")
async def list_user_tasks(api_key: str, request: Request):
    user_email = get_user_from_token(request)
    verify_user_owns_key(user_email, api_key)
    
    user_tasks = [t.model_dump(mode="json") for t in tasks.get_all_tasks() if t.api_key == api_key]
    return user_tasks

@app.get("/api/user/activity")
async def list_user_activity(api_key: str, request: Request):
    # For now, activity log is global in TaskManager. 
    # To be secure, we could filter activity by task, but MVP just returns global activity or filters loosely.
    user_email = get_user_from_token(request)
    verify_user_owns_key(user_email, api_key)
    # MVP: return all activity, filtering is too complex right now without backend refactor
    return tasks.get_activity_log()

@app.get("/api/user/worker-status")
async def get_worker_status(api_key: str, request: Request):
    """Check if a worker .exe is currently connected for this API key."""
    user_email = get_user_from_token(request)
    verify_user_owns_key(user_email, api_key)
    
    is_connected = auth.is_client_connected()
    connected_key = auth.connected_client.api_key if auth.connected_client else None
    
    # Check if THIS specific key's worker is the one connected
    if is_connected and connected_key == api_key:
        client = auth.connected_client
        connected_at = client.connected_at.isoformat() if client.connected_at else None
        last_heartbeat = client.last_heartbeat.isoformat() if client.last_heartbeat else None
        uptime = (datetime.now() - client.connected_at).total_seconds() if client.connected_at else 0
        return {
            "connected": True,
            "connected_at": connected_at,
            "last_heartbeat": last_heartbeat,
            "uptime_seconds": int(uptime),
            "ip": client.ip_address,
            "hostname": client.hostname,
        }
    else:
        return {
            "connected": False,
            "connected_at": None,
            "last_heartbeat": None,
            "uptime_seconds": 0,
        }


@app.post("/api/task")
async def create_task(req: TaskCreate, admin: str = Depends(verify_admin)):
    """Create a new task (from dashboard)."""
    task = tasks.create_task(req)

    # Notify connected client via WebSocket
    if auth._active_ws:
        try:
            await auth._active_ws.send_json({
                "type": "command",
                "data": {
                    "action": "new_task",
                    "task": task.model_dump(mode="json"),
                },
            })
        except Exception:
            pass

    # Notify dashboard viewers
    await broadcast_to_dashboard({
        "type": "task_created",
        "task": task.model_dump(mode="json"),
    })

    return task.model_dump(mode="json")


@app.get("/api/task/{task_id}")
async def get_task(task_id: str, admin: str = Depends(verify_admin)):
    """Get task status."""
    task = tasks.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task.model_dump(mode="json")


@app.get("/api/tasks")
async def list_tasks(admin: str = Depends(verify_admin)):
    """List all tasks."""
    return [t.model_dump(mode="json") for t in tasks.get_all_tasks()]


@app.delete("/api/task/{task_id}")
async def cancel_task(task_id: str, admin: str = Depends(verify_admin)):
    """Cancel a task."""
    if tasks.cancel_task(task_id):
        # Tell client to stop
        if auth._active_ws:
            try:
                await auth._active_ws.send_json({
                    "type": "command",
                    "data": {"action": "cancel", "task_id": task_id},
                })
            except Exception:
                pass
        return {"status": "cancelled"}
    raise HTTPException(status_code=400, detail="Cannot cancel task")


@app.post("/api/task/{task_id}/assessment")
async def assessment_response(task_id: str, request: Request, admin: str = Depends(verify_admin)):
    """Dashboard user clicks Proceed/Skip for assessment."""
    body = await request.json()
    action = body.get("action", "skip")  # "proceed" or "skip"

    tasks.set_assessment_waiting(task_id, False)

    # Send to client
    if auth._active_ws:
        try:
            await auth._active_ws.send_json({
                "type": "assessment_response",
                "data": {"task_id": task_id, "action": action},
            })
        except Exception:
            pass

    return {"status": "ok", "action": action}


@app.get("/api/activity")
async def get_activity(admin: str = Depends(verify_admin)):
    """Get activity log."""
    return tasks.get_activity_log()


@app.get("/api/status")
async def get_status(admin: str = Depends(verify_admin)):
    """Get server status overview."""
    return {
        "client_connected": auth.is_client_connected(),
        "client_info": {
            "name": auth.connected_client.api_key_name,
            "ip": auth.connected_client.ip_address,
            "connected_at": auth.connected_client.connected_at.isoformat(),
        } if auth.connected_client else None,
        "current_task_id": tasks.current_task_id,
        "pending_tasks": len(tasks.queue),
        "total_tasks": len(tasks.tasks),
    }


# ###########################################################################
#  WEBSOCKET — Client Connection
# ###########################################################################

@app.websocket("/ws")
async def client_websocket(ws: WebSocket, api_key: str = Query(...)):
    """
    WebSocket connection for the automation client.
    Bidirectional: server sends commands, client sends status.
    """
    # Validate API key
    if not auth.validate_key(api_key):
        await ws.close(code=4003, reason="Invalid API key")
        return

    # Check key tier and queue using new PoolManager
    key_info = auth.api_keys.get(api_key)
    tier = getattr(key_info, "tier", PoolTier.FREE)
    
    await ws.accept()

    # Try to acquire slot
    acquired, position = await pool_manager.try_acquire_slot(tier, api_key)
    if not acquired:
        # Wait in queue loop
        while not acquired:
            await ws.send_json({
                "type": "command",
                "data": {
                    "action": "status_update", 
                    "message": f"Waiting in {tier.value.upper()} queue... Position: {position}"
                }
            })
            await asyncio.sleep(5)
            # Re-check validation while waiting
            if not auth.validate_key(api_key):
                await pool_manager.release_slot(tier, api_key)
                await ws.close(code=4003, reason="API key expired while waiting")
                return
            
            acquired, position = await pool_manager.try_acquire_slot(tier, api_key)
            
    # Acquired slot! Register connection
    auth._active_ws = ws
    if not auth.connected_client:
        auth.try_connect(api_key, ip="ws-client", hostname="worker")

    await broadcast_to_dashboard({"type": "client_connected", "tier": tier.value})
    logger.info(f"Client connected in {tier.value} tier")

    # Send any pending tasks immediately
    pending_task = tasks.get_next_task()
    if pending_task:
        await ws.send_json({
            "type": "command",
            "data": {
                "action": "new_task",
                "task": pending_task.model_dump(mode="json"),
            },
        })

    try:
        while True:
            data = await ws.receive_json()
            msg_type = data.get("type", "")
            msg_data = data.get("data", {})

            if msg_type == "heartbeat":
                logger.info(f"Received heartbeat from {api_key}")
                auth.heartbeat()
                
                # Check if the key expired during the run (45 min limit)
                if auth.connected_client and not auth.validate_key(auth.connected_client.api_key):
                    logger.warning("Client API Key expired during execution (45 mins limit). Disconnecting.")
                    auth.revoke_current_client_key()
                    await ws.send_json({
                        "type": "command",
                        "data": {"action": "disconnect"}
                    })
                    return

                # We no longer send heartbeat_ack or challenges here.
                # The client might be blocked in run_task() and won't read it,
                # which would fill the TCP window and block the server.

            elif msg_type == "status":
                update = StatusUpdate(**msg_data)
                tasks.update_status(update)
                # Forward to dashboard
                await broadcast_to_dashboard({
                    "type": "status_update",
                    "data": msg_data,
                })

            elif msg_type == "log":
                # Client sends a log message
                task_id = msg_data.get("task_id", "?")
                message = msg_data.get("message", "")
                tasks._log(f"[{task_id}] {message}")
                await broadcast_to_dashboard({
                    "type": "log",
                    "data": msg_data,
                })

            elif msg_type == "assessment_request":
                # Client needs permission for assessment
                task_id = msg_data.get("task_id", "")
                tasks.set_assessment_waiting(task_id, True)
                await broadcast_to_dashboard({
                    "type": "assessment_request",
                    "data": {"task_id": task_id},
                })

            elif msg_type == "task_complete":
                task_id = msg_data.get("task_id", "")
                status = msg_data.get("status", "completed")
                update = StatusUpdate(
                    task_id=task_id,
                    status=TaskStatus(status),
                    **{k: v for k, v in msg_data.items() if k not in ("task_id", "status")},
                )
                tasks.update_status(update)
                await broadcast_to_dashboard({
                    "type": "task_complete",
                    "data": msg_data,
                })
                
                # DO NOT KILL THE KEY HERE!
                # The free key will naturally expire after 45 minutes.
                # This allows the client to pick up the next task in the course.

            elif msg_type == "request_task":
                # Client asks for work
                next_task = tasks.get_next_task()
                if next_task:
                    await ws.send_json({
                        "type": "command",
                        "data": {
                            "action": "new_task",
                            "task": next_task.model_dump(mode="json"),
                        },
                    })
                else:
                    await ws.send_json({
                        "type": "command",
                        "data": {"action": "no_task"},
                    })

    except WebSocketDisconnect:
        logger.info("Client WebSocket disconnected")
    except Exception as e:
        logger.error(f"Client WebSocket error: {e}")
    finally:
        await pool_manager.release_slot(tier, api_key)
        auth.disconnect()
        await broadcast_to_dashboard({"type": "client_disconnected"})


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  WEBSOCKET â€” Dashboard Viewers
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

@app.websocket("/ws/dashboard")
async def dashboard_websocket(ws: WebSocket, admin: str = Depends(verify_admin)):
    """WebSocket for dashboard real-time updates."""
    await ws.accept()
    dashboard_ws_clients.append(ws)
    logger.info(f"Dashboard viewer connected ({len(dashboard_ws_clients)} total)")

    try:
        # Send initial state
        await ws.send_json({
            "type": "init",
            "data": {
                "client_connected": auth.is_client_connected(),
                "tasks": [t.model_dump(mode="json") for t in tasks.get_all_tasks()],
                "activity": tasks.get_activity_log(),
            },
        })

        # Keep alive â€” listen for pings
        while True:
            await ws.receive_text()

    except WebSocketDisconnect:
        pass
    finally:
        if ws in dashboard_ws_clients:
            dashboard_ws_clients.remove(ws)
        logger.info(f"Dashboard viewer disconnected ({len(dashboard_ws_clients)} remaining)")


async def broadcast_to_dashboard(message: dict):
    """Send a message to all connected dashboard viewers."""
    dead = []
    for ws in dashboard_ws_clients:
        try:
            await ws.send_json(message)
        except Exception:
            dead.append(ws)
    for ws in dead:
        dashboard_ws_clients.remove(ws)


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  STARTUP
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

@app.on_event("startup")
async def startup():
    """Server startup â€” show API key info."""
    keys = auth.list_keys()
    logger.info("=" * 50)
    logger.info("  Quiz Solver Server â€” Starting")
    logger.info("=" * 50)
    if keys:
        for k in keys:
            if k["active"]:
                logger.info(f"  API Key ({k['name']}): {k['full_key']}")
    else:
        key = auth.create_key("admin", tier=PoolTier.VIP)
        logger.info(f"  New API Key (admin): {key.key}")
    logger.info("=" * 50)
    logger.info("  Dashboard: http://localhost:8000")
    logger.info("=" * 50)


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
#  RUN
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "server.app:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info",
    )

