import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    content = f.read()

# 1. Add imports for PaymentDB and TicketDB
import_injection = """
from server.user_db import UserDB
from server.payment_db import PaymentDB
from server.ticket_db import TicketDB
"""
content = re.sub(r'from server\.user_db import UserDB', import_injection.strip(), content)

# 2. Instantiate DBs
state_injection = """
config = ConfigManager()
user_db = UserDB()
payment_db = PaymentDB()
ticket_db = TicketDB()
pool_manager = PoolManager(config)
"""
content = re.sub(r'config = ConfigManager\(\)\nuser_db = UserDB\(\)\npool_manager = PoolManager\(config\)', state_injection.strip(), content)

# 3. Save payment in verify_razorpay_payment
verify_injection = """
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
    tier = PoolTier(tier_str)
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
"""
content = re.sub(r'# Verify signature.*?time_limit = pool_cfg\.time_limit_minutes if pool_cfg else 60', verify_injection.strip(), content, flags=re.DOTALL)

# 4. Add the new API endpoints
new_endpoints = """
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
"""
content = re.sub(r'@app\.post\(\"/api/webhook/razorpay\"\)', new_endpoints.strip(), content)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("app.py patched!")
