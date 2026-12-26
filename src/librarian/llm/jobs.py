"""LLM calls as core.jobs `llm` jobs (LLM_MODE=jobs), answered by the ai-worker."""

import hashlib
import json
import sys
import time

from pydantic import BaseModel, ValidationError

from librarian.llm.config import TEMPERATURE, TOP_P
from librarian.settings import Settings

MODEL_CLASS = "small"
# Not part of the input hash, and a requeue reuses the stored payload: raising this
# only takes effect for a kind once its `version` is bumped.
MAX_TOKENS = 2048
EXIT_WAITING = 75  # EX_TEMPFAIL: jobs are queued, run again later


class Unanswered(Exception):
    """A call has no usable result."""


class Waiting(Unanswered):
    """The job is queued or running."""


class JobFailed(Unanswered):
    """The job failed, or its result is unusable."""


class JobQueue:
    """The queue as one run sees it."""

    def __init__(self):
        try:
            from home_jobs import JobClient, dedupe_key
        except ImportError as error:
            raise SystemExit(
                "Error: LLM_MODE=jobs needs the home-jobs package (extra 'jobs')."
            ) from error
        settings = Settings()
        postgres_url = settings.database_url()
        if not postgres_url:
            raise SystemExit("Error: LLM_MODE=jobs needs POSTGRES_URL.")
        self.client = JobClient.connect(postgres_url, worker_id="librarian")
        self.dedupe_key = dedupe_key
        self.wait_seconds = settings.llm_wait
        self.deadline: float | None = None  # shared by every wait in the run
        self.requeued: set[int] = set()
        self.waiting: set[int] = set()
        self.failed: dict[int, str] = {}
        self.failed_before: dict[int, str] = {}  # failed or dead when enqueued

    def fetch(self, prompts: list[str], response_model: type[BaseModel]) -> list:
        """Enqueue every prompt, then wait. Returns the jobs as they now stand."""
        jobs = [self._enqueue(prompt, response_model) for prompt in prompts]
        # Noted before requeueing: with an on-demand worker, such a job is only
        # ever seen as failed at the start of a run, never at the end of one.
        for job in jobs:
            if job.status in ("failed", "dead"):
                self.failed_before[job.id] = f"{job.kind} job {job.id}: {job.error}"
        if self.deadline is None:
            self.deadline = time.monotonic() + self.wait_seconds
        return [self._settle(job, self.deadline) for job in jobs]

    def _enqueue(self, prompt: str, response_model):
        kind = response_model.kind
        prompt_version = f"{kind}/{response_model.version}"
        schema = response_model.model_json_schema()
        request = json.dumps([prompt, schema], sort_keys=True)
        input_sha256 = hashlib.sha256(request.encode()).hexdigest()
        payload = {
            "prompt_version": prompt_version,
            "messages": [{"role": "user", "content": prompt}],
            "json_schema": schema,
            "options": {
                "temperature": TEMPERATURE,
                "top_p": TOP_P,
                "max_tokens": MAX_TOKENS,
            },
            "input_sha256": input_sha256,
        }
        return self.client.enqueue(
            kind,
            "llm",
            payload,
            model_class=MODEL_CLASS,
            dedupe_key=self.dedupe_key(kind, input_sha256, prompt_version, MODEL_CLASS),
        )

    def _settle(self, job, deadline: float):
        while True:
            if job.status in ("failed", "dead") and job.id not in self.requeued:
                self.requeued.add(job.id)
                self.client.requeue(job.id)
            elif job.finished:
                return job
            try:
                job = self.client.wait(job.id, max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                return self.client.get(job.id) or job

    def output[T: BaseModel](self, prompt: str, response_model: type[T]) -> T:
        [job] = self.fetch([prompt], response_model)
        if job.status == "done":
            try:
                return response_model.model_validate(job.result["output"])
            except ValidationError as error:
                # Done jobs are never retried: only a new version makes a new job
                self.failed[job.id] = (
                    f"{job.kind} job {job.id}: result fails validation; "
                    f"bump the version of {job.kind}"
                )
                raise JobFailed(self.failed[job.id]) from error
        if job.finished:
            self.failed[job.id] = f"{job.kind} job {job.id}: {job.error}"
            raise JobFailed(self.failed[job.id])
        self.waiting.add(job.id)
        raise Waiting(f"{job.kind} job {job.id} is waiting for inference")


_queue: JobQueue | None = None


def enabled() -> bool:
    return Settings().llm_mode == "jobs"


def queue() -> JobQueue:
    global _queue
    if _queue is None:
        _queue = JobQueue()
    return _queue


def finish_run() -> None:
    """End the run: exit 1 if a job failed, EXIT_WAITING if any is unfinished."""
    global _queue
    run, _queue = _queue, None
    if run is None:
        return
    unresolved = {
        job_id: f"{message} (requeued, run again)"
        for job_id, message in run.failed_before.items()
        if getattr(run.client.get(job_id), "status", None) != "done"
    }
    run.client.close()
    if failed := unresolved | run.failed:
        sys.exit("Error: LLM jobs failed: " + "; ".join(failed.values()))
    if run.waiting:
        print(
            "Waiting for inference: run again once the AI worker has run.",
            file=sys.stderr,
        )
        sys.exit(EXIT_WAITING)
