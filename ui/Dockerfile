# Build context is the REPO ROOT (see docker-compose.yml): `docker build -f ui/Dockerfile .`
FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY ui/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt
COPY ui/app.py ui/api.py ui/views.py ui/guide.py ui/tour.py ui/style.py ui/scroll.py ui/render.py ui/seo.py ./
COPY ui/static ./static
COPY ui/samples ./samples
COPY ui/.streamlit ./.streamlit
# Title, description and portfolio link in the HTML itself; stops the build if Streamlit's page has changed.
RUN python seo.py

RUN useradd --system --uid 10001 --create-home --home-dir /home/app app
ENV HOME=/home/app
USER app
EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.port", "8501", "--server.address", "0.0.0.0"]
