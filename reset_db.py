import sqlite3
conn = sqlite3.connect('/home/ubuntu/quiz-solver/server/users.db')
conn.execute('UPDATE users SET last_free_key_at = NULL')
conn.commit()
