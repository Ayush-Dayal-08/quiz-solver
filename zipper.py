import zipfile
import os

exe_path = "/home/ubuntu/quiz-solver/dist/quiz-solver.exe"
zip_path = "/home/ubuntu/quiz-solver/dist/quiz-solver.zip"

print("Zipping...")
with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as z:
    z.write(exe_path, os.basename(exe_path))
print("Done!")
