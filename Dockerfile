FROM python:3.13-slim

WORKDIR /app

ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir uv==0.8.0

# uv sync builds the project itself, so the source has to be there first
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --extra jobs --no-cache

ENV PATH="/app/.venv/bin:$PATH"

# No HEALTHCHECK: this is a run-to-completion job, not a service.
# Catalogues the PDFs under BOOK_PATH. For a reading plan, run interactively:
#   docker run -it ... librarian python src/scripts/create_curriculum.py
CMD ["python", "src/scripts/populate_library.py"]
