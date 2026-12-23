from typing import TypeVar

import requests
from pydantic import BaseModel, ValidationError

from librarian.llm import jobs
from librarian.llm.config import (
    BASE_URL,
    GENERATE_ENDPOINT,
    MODEL,
    TEMPERATURE,
    TOP_P,
    NUM_CTX,
    TIMEOUT
)

URL = f"{BASE_URL}{GENERATE_ENDPOINT}"

ResponseT = TypeVar("ResponseT", bound=BaseModel)


class InvalidReply(ValueError):
    """The LLM's reply did not match the requested schema."""


class Agent:
    def __init__(self, model: str | None = MODEL, url: str = URL):
        self.model = model
        self.url = url

    def call(self, prompt: str, response_model: type[ResponseT]) -> ResponseT:
        """Ask for JSON matching response_model; raise InvalidReply if it is not."""
        if jobs.enabled():
            return jobs.queue().output(prompt, response_model)

    # if self.model:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "format": response_model.model_json_schema(),
            "options": {
                "temperature": TEMPERATURE,
                "top_p": TOP_P,
                "num_ctx": NUM_CTX,
            },
            "stream": False,
        }
    # else:
    #     raise AttributeError("model not set")

    # if URL:
        response = requests.post(self.url, json=payload, timeout=TIMEOUT)
        response.raise_for_status()
    # else:
    #     raise AttributeError("URL not set")
        print(response)
        try:
            return response_model.model_validate_json(response.json()["response"])
        except ValidationError as error:
            raise InvalidReply(
                f"invalid {response_model.__name__} from LLM: {error}"
            ) from error

    def prefetch(
        self, prompts: list[str], response_model: type[ResponseT]
    ) -> list[ResponseT | None]:
        """Jobs mode: enqueue a batch and wait. None where there is no result."""
        results = []
        for job in jobs.queue().fetch(prompts, response_model):
            try:
                output = job.result["output"] if job.status == "done" else None
                results.append(response_model.model_validate(output))
            except ValidationError:
                results.append(None)
        return results
