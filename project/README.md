# SmartAttend — Advanced Face Recognition and Student Performance Analytics

This upgraded Flask/SQLite project adds webcam face enrollment, pretrained deep-learning face embeddings, automatic attendance, marks entry, and average-score analytics.

## Install (Windows)
Use Python 3.10 or 3.11 as a practical starting point. Open Command Prompt in this folder:

```bat
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`face_recognition` relies on dlib and a pretrained deep-learning model. Windows is not officially supported by that package, so installation may fail depending on Python version and available build tools. Official docs: https://face-recognition.readthedocs.io/en/latest/readme.html

## Run
```bat
python app.py
```
Open http://127.0.0.1:5000. Demo login: `admin` / `Admin@123`. Change the demo password and set a strong `SECRET_KEY` before use beyond local demonstration.

## Workflow
1. Add students on the Students page.
2. Open Face Register, select a student, start the webcam, and capture one clear face. Repeat for each student.
3. Open Face Attendance and click Recognize & mark present. Attendance is stored in SQLite.
4. Use Performance to enter marks and view average percentages. Manual attendance remains available.

## Important limitations
- This is an academic local demo, not a production-ready attendance system. The default match threshold requires local validation.
- No liveness detection is implemented; a photo or screen may fool the system. Keep teacher review/manual fallback.
- Obtain informed consent before collecting face data, limit access, secure the database, and establish a retention/deletion policy.
- Face recognition can produce false matches or misses due to lighting, pose, camera, and demographic performance differences. Do not use it as the sole evidence for disciplinary or high-stakes decisions.
