FROM python:3.11-slim
WORKDIR /app
COPY requirements-posting.txt .
RUN pip install --no-cache-dir -r requirements-posting.txt
COPY posting.py posting_state.py posting_service.py service.py standby.py ./
RUN python -c "import urllib.request; urllib.request.urlretrieve('https://truststore.pki.rds.amazonaws.com/us-east-2/us-east-2-bundle.pem', '/app/rds-ca.pem')"
EXPOSE 8080
CMD ["python", "service.py"]
