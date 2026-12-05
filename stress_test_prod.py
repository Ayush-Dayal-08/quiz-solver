import requests
import time
import base64

API = "https://api.ayush-dayal.tech"
AUTH = ("admin", "datayal.1")

print("1. Testing public endpoint (/api/status)")
try:
    r = requests.get(f"{API}/api/status", timeout=5)
    print(f"Status: {r.status_code}")
    print(r.json())
except Exception as e:
    print(f"Failed: {e}")

print("\n2. Testing pool settings endpoint")
try:
    r = requests.get(f"{API}/api/pools", timeout=5)
    print(f"Status: {r.status_code}")
    print(r.json())
except Exception as e:
    print(f"Failed: {e}")

print("\n3. Testing Admin configuration endpoint (Basic Auth)")
try:
    r = requests.get(f"{API}/api/admin/config", auth=AUTH, timeout=5)
    print(f"Status: {r.status_code}")
    print(r.json())
except Exception as e:
    print(f"Failed: {e}")

print("\n4. Testing Create Task (Auth required)")
try:
    r = requests.post(f"{API}/api/tasks", json={
        "title": "Stress Test Course",
        "action": "Complete Quiz 1",
        "platform": "Moodle",
        "credentials": {"username": "testuser", "password": "testpassword"}
    }, auth=AUTH, timeout=5)
    print(f"Status: {r.status_code}")
    print(r.json())
except Exception as e:
    print(f"Failed: {e}")

print("\n5. Wait a bit, then fetch tasks list")
time.sleep(2)
try:
    r = requests.get(f"{API}/api/tasks", auth=AUTH, timeout=5)
    print(f"Status: {r.status_code}")
    tasks = r.json()
    print(f"Total tasks in queue: {len(tasks)}")
except Exception as e:
    print(f"Failed: {e}")
