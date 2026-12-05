import asyncio
import websockets
import json
import logging

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(message)s')

# Replace with your local or cloud server URL
SERVER_WS_URL = "ws://152.67.160.207:8000/ws"
# Replace with valid test keys you have for each tier
FREE_KEYS = [
    "qsk_free_1", "qsk_free_2", "qsk_free_3", "qsk_free_4"
]
VIP_KEYS = [
    "qsk_vip_1", "qsk_vip_2", "qsk_vip_3", "qsk_vip_4"
]
PRIVATE_KEYS = [
    "qsk_private_1", "qsk_private_2", "qsk_private_3", "qsk_private_4"
]

async def connect_client(client_id, api_key):
    url = f"{SERVER_WS_URL}?api_key={api_key}"
    try:
        async with websockets.connect(url) as ws:
            logging.info(f"[{client_id}] WebSocket Connected (Auth OK). Waiting for queue slot...")
            
            # Read first message
            while True:
                msg = await ws.recv()
                data = json.loads(msg)
                
                if data.get("type") == "client_connected":
                    tier = data.get("tier")
                    logging.info(f"[{client_id}] 🟢 ACQUIRED SLOT! (Tier: {tier})")
                    # Keep connection alive for 10 seconds to block others
                    await asyncio.sleep(10)
                    logging.info(f"[{client_id}] Disconnecting gracefully.")
                    break
                elif data.get("type") == "command" and data["data"]["action"] == "status_update":
                    msg_text = data["data"]["message"]
                    logging.info(f"[{client_id}] 🟡 QUEUED: {msg_text}")
    except Exception as e:
        logging.error(f"[{client_id}] Error: {e}")

async def run_test(tier_name, keys):
    logging.info(f"\n{'='*40}\n🚀 STARTING {tier_name.upper()} TIER TEST\n{'='*40}")
    tasks = []
    for i, key in enumerate(keys):
        tasks.append(connect_client(f"Client-{i+1}", key))
        # Stagger slightly so they arrive in order
        await asyncio.sleep(0.5)
        
    await asyncio.gather(*tasks)
    logging.info(f"✅ {tier_name.upper()} TIER TEST COMPLETE\n")

async def main():
    # To run this, you need to actually create these mock keys on the server first!
    await run_test("FREE (Max 1)", FREE_KEYS)
    await run_test("VIP (Max 2)", VIP_KEYS)
    await run_test("PRIVATE (Unlimited)", PRIVATE_KEYS)

if __name__ == "__main__":
    asyncio.run(main())
