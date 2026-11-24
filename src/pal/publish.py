"""Optional: notify ssx-live over RabbitMQ, in zocalo's recipe-wrapper format.

RabbitMQ only carries notifications. State lives in SQLite and the results
files, so if the broker is down nothing is lost: ssx-live catches up from the
files when a page is reloaded.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from .config import Config
from .db import Database

logger = logging.getLogger(__name__)


def recipe_wrapper(params: dict, payload: dict) -> dict:
    return {
        "recipe": {
            "1": {"service": "pal", "queue": "pal.notify", "parameters": params},
            "start": [[1, {}]],
        },
        "recipe-pointer": 1,
        "recipe-path": [],
        "environment": {},
        "payload": payload,
    }


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


class Publisher:
    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db
        self.rmq = config.features.rabbitmq
        self.enabled = self.rmq.enabled
        if self.enabled:
            try:
                import aio_pika  # noqa: F401
            except ImportError:
                logger.error(
                    "rabbitmq enabled but aio-pika is not installed; disabling"
                )
                self.enabled = False

    def _params(self, run: int) -> dict:
        return {
            "session": self.config.visit.name,
            "dcid": str(run),  # ssx-live decodes dcid as a string
            "experiment-type": self.config.features.experiment_type,
        }

    def _key(self, suffix: str = "") -> str:
        base = f"beamlines.{self.config.features.beamline}"
        return f"{base}.{suffix}" if suffix else base

    def messages_for_results(
        self, run: int, hitfind_dir: Path
    ) -> list[tuple[str, dict]]:
        params = self._params(run)
        messages = [(self._key(), recipe_wrapper(params, {}))]
        for record in read_jsonl(hitfind_dir / "pia.json"):
            messages.append((self._key("pia"), recipe_wrapper(params, record)))
        for record in read_jsonl(hitfind_dir / "index.json"):
            messages.append((self._key("index"), recipe_wrapper(params, record)))
        return messages

    def send(self, messages: list[tuple[str, dict]]) -> bool:
        if not self.enabled or not messages:
            return False
        url = self.rmq.amqp_url()
        if not url:
            logger.error("rabbitmq enabled but no url configured")
            return False
        try:
            asyncio.run(self._send(url, messages))
            return True
        except Exception as e:  # noqa: BLE001 - never let the broker break processing
            logger.warning("Publishing to RabbitMQ failed: %s", e)
            return False

    async def _send(self, url: str, messages: list[tuple[str, dict]]) -> None:
        import aio_pika

        connection = await aio_pika.connect(url, timeout=10)
        async with connection:
            channel = await connection.channel()
            exchange = await channel.get_exchange(self.rmq.exchange, ensure=False)
            for key, body in messages:
                await exchange.publish(
                    aio_pika.Message(
                        json.dumps(body).encode(), content_type="application/json"
                    ),
                    routing_key=key,
                )

    # Listener interface

    def run_ready(self, run: int) -> None:
        if not self.enabled:
            return
        key = f"collection:{run}"
        if self.db.mark_published(key):
            if not self.send([(self._key(), recipe_wrapper(self._params(run), {}))]):
                self.db.unmark_published(key)

    def job_finished(self, job: dict) -> None:
        if not self.enabled or job["stage"] != "integrate":
            return
        hitfind = job["inputs"].get("context", {}).get("hitfind_dir")
        if not hitfind:
            return
        run = int(job["target"].split(":", 1)[1])
        key = f"results:{job['id']}"
        if self.db.mark_published(key):
            if not self.send(self.messages_for_results(run, Path(hitfind))):
                self.db.unmark_published(key)
