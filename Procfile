web: WORKER=0 gunicorn -k uvicorn.workers.UvicornWorker -w 3 -b 0.0.0.0:$PORT app:app
worker: python worker.py
