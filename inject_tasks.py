import requests
import time

print('Injecting fake tasks to populate Trending Courses...')

for i in range(10):
    res = requests.post('http://localhost:8000/api/task', headers={'Authorization': 'Basic YWRtaW46ZGF0YXlhbC4x'}, json={
        'course_code': 'MKTG 101' if i < 5 else ('CS 202' if i < 8 else 'MATH 300'),
        'modules': [1],
        'api_key': 'qsk_f0b484dc36887cf8eaadb060bd129128',
        'is_ghost_mode': False
    })
    if res.status_code == 200:
        print("Success:", res.json())
    else:
        print("Failed:", res.text)
