# The cloud partner agents (workout, diet, health): one image, one agent per container.
#   docker run ... swe-final-partners python -m partners diet
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY partners partners
# Editable: the package finds config.yaml and feeds/ next to it in /app.
RUN pip install --no-cache-dir -e . \
 && useradd --system --uid 10001 --no-create-home partner
COPY config.yaml ./
COPY feeds feeds
USER partner
EXPOSE 9101 9102 9103
CMD ["python", "-m", "partners", "workout"]
