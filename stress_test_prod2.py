import requests
import time

API = "https://api.ayush-dayal.tech"
AUTH = ("admin", "datayal.1")

# We need a valid API key to create a task
# Let's create an admin key first
print("\nCreating a VIP key for testing...")
try:
    r = requests.post(f"{API}/api/admin/keys?owner_name=stress_test&tier=vip", auth=AUTH, timeout=5)
    key_data = r.json()
    test_key = key_data["full_key"]
    print(f"Created Key: {test_key}")
except Exception as e:
    print(f"Failed: {e}")
    exit(1)

print("\nCreating 3 concurrent tasks to test load...")
for i in range(3):
    try:
        r = requests.post(f"{API}/api/user/task", json={
            "api_key": test_key,
            "target_url": f"https://moodle.amityonline.com/test{i}",
            "auto_submit": False
        }, timeout=5)
        print(f"Task {i+1}: {r.status_code}")
    except Exception as e:
        print(f"Failed {i}: {e}")

print("\nFetching task list from Admin Panel API...")
try:
    r = requests.get(f"{API}/api/tasks", auth=AUTH, timeout=5)
    tasks = r.json()
    print(f"Total active tasks on server: {len(tasks)}")
except Exception as e:
    print(f"Failed: {e}")

print("\nCleaning up (Deleting the test tasks by expiring the key)...")
try:
    requests.delete(f"{API}/api/admin/keys/{test_key.split('_')[1]}", auth=AUTH)
    print("Cleanup done.")
except:
    pass
