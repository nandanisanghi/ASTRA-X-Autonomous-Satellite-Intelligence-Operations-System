FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY frontend ./frontend
# Loads the shipped models (trains them only if backend/models is missing)
RUN cd backend && python -c "from astra.engine import Engine; Engine('data/astra.db')"
EXPOSE 8000
CMD ["python", "backend/main.py", "--host", "0.0.0.0", "--port", "8000"]
