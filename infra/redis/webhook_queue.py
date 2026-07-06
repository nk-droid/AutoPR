import os
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import redis.asyncio as redis
from pydantic import BaseModel, Field

from core.orchestrator.models import RunType
from infra.github.models import IssueToPRContext, PRToMergeContext
from observability.tracing import inject_trace_context
from observability.metrics import QUEUE_DEPTH

import logging

logger = logging.getLogger("autopr.queue")

WebhookJob = IssueToPRContext | PRToMergeContext


class WebhookQueueMessage(BaseModel):
    """Serializable queue envelope for webhook and resume workflow messages."""

    message_id: str = Field(default_factory=lambda: str(uuid4()))
    enqueued_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    attempts: int = 0
    kind: str = "webhook"
    run_type: RunType
    job_payload: dict[str, Any] = Field(default_factory=dict)
    resume_payload: dict[str, Any] = Field(default_factory=dict)
    last_error: str = ""
    trace_context: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_job(cls, job: WebhookJob) -> "WebhookQueueMessage":
        """
        Wrap a webhook workflow job in a queue message.

        Args:
            job: Issue-to-PR or PR-to-merge job built from a webhook.

        Returns:
            Queue message containing the serialized webhook job.
        """

        return cls(
            kind="webhook",
            run_type=job.run_type,
            job_payload=job.model_dump(mode="json"),
        )

    @classmethod
    def from_resume(
        cls,
        *,
        run_type: RunType,
        run_id: str,
        request_id: str,
        stage_index: int,
        context: dict[str, Any],
    ) -> "WebhookQueueMessage":
        """
        Wrap a human-review resume request in a queue message.

        Args:
            run_type: Workflow type that originally requested review.
            run_id: Stored run to resume.
            request_id: Review request that was approved.
            stage_index: Pipeline stage index to resume from.
            context: Persisted review context captured at the gate.

        Returns:
            Queue message containing the serialized resume payload.
        """

        return cls(
            kind="resume",
            run_type=run_type,
            resume_payload={
                "run_id": run_id,
                "request_id": request_id,
                "stage_index": int(stage_index),
                "context": context,
            },
        )

    def to_job(self) -> WebhookJob:
        """
        Rehydrate the webhook job payload into its validated context model.

        Returns:
            Issue-to-PR or PR-to-merge job context.
        """

        if self.run_type == RunType.ISSUE_TO_PR:
            return IssueToPRContext.model_validate(self.job_payload)
        if self.run_type == RunType.PR_TO_MERGE:
            return PRToMergeContext.model_validate(self.job_payload)
        raise ValueError(f"Unsupported run_type: {self.run_type}")


class RedisWebhookQueue:
    """Redis-backed queue that separates pending, processing, and dead-letter jobs."""

    def __init__(
        self,
        *,
        redis_client: redis.Redis,
        queue_key: str,
        processing_key: str,
        dlq_key: str,
        max_attempts: int,
    ) -> None:
        self._redis = redis_client
        self._queue_key = queue_key
        self._processing_key = processing_key
        self._dlq_key = dlq_key
        self._max_attempts = max_attempts

    @classmethod
    def from_env(cls) -> "RedisWebhookQueue":
        """
        Build the webhook queue from environment configuration.

        Returns:
            Redis webhook queue using configured URL, keys, and retry limits.
        """

        redis_url = os.getenv("AUTOPR_REDIS_URL", "redis://localhost:6379/0")
        queue_key = os.getenv("AUTOPR_WEBHOOK_QUEUE_KEY", "autopr:webhook:queue")
        processing_key = os.getenv("AUTOPR_WEBHOOK_PROCESSING_KEY", "autopr:webhook:processing")
        dlq_key = os.getenv("AUTOPR_WEBHOOK_DLQ_KEY", "autopr:webhook:dlq")
        max_attempts = int(os.getenv("AUTOPR_WEBHOOK_MAX_ATTEMPTS", "5"))

        client = redis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_timeout=None,
            socket_connect_timeout=10,
            socket_keepalive=True,
            health_check_interval=30,
        )

        return cls(
            redis_client=client,
            queue_key=queue_key,
            processing_key=processing_key,
            dlq_key=dlq_key,
            max_attempts=max_attempts,
        )

    async def enqueue(self, job: WebhookJob) -> str:
        """
        Enqueue a new job to the webhook queue.

        Args:
            job: The WebhookJob to enqueue, which can be either an IssueToPRContext or PRToMergeContext.

        Returns:
            The message ID of the enqueued job.
        """

        message = WebhookQueueMessage.from_job(job)
        message.trace_context = inject_trace_context()
        await self._redis.lpush(self._queue_key, message.model_dump_json())
        await self._update_queue_metrics()
        logger.debug(
            "message enqueued",
            extra={
                "event": "message_enqueued",
                "message_id": message.message_id,
                "kind": message.kind,
                "run_type": message.run_type.value,
            },
        )
        return message.message_id

    async def enqueue_resume(
        self,
        *,
        run_type: RunType,
        run_id: str,
        request_id: str,
        stage_index: int,
        context: dict[str, Any],
    ) -> str:
        """
        Enqueue a resume message to the webhook queue.

        Args:
            run_type: The type of the run (e.g., ISSUE_TO_PR, PR_TO_MERGE).
            run_id: The ID of the run to resume.
            request_id: The ID of the specific request within the run to resume.
            stage_index: The index of the pipeline stage to resume from.
            context: Additional context to pass to the resumed stage.

        Returns:
            The message ID of the enqueued resume message.
        """

        message = WebhookQueueMessage.from_resume(
            run_type=run_type,
            run_id=run_id,
            request_id=request_id,
            stage_index=stage_index,
            context=context,
        )

        message.trace_context = inject_trace_context()
        await self._redis.lpush(self._queue_key, message.model_dump_json())
        await self._update_queue_metrics()
        logger.debug(
            "resume message enqueued",
            extra={
                "event": "message_enqueued",
                "message_id": message.message_id,
                "kind": message.kind,
                "run_type": message.run_type.value,
                "run_id": run_id,
            },
        )
        return message.message_id

    async def reserve(self, timeout_sec: int = 0) -> tuple[WebhookQueueMessage, str] | None:
        """
        Reserve a message from the webhook queue for processing.

        Args:
            timeout_sec: Time to wait for a message, or 0 to return immediately.

        Returns:
            The reserved message and its raw JSON, or None if no message was available.
        """

        raw_message = await self._redis.blmove(
            self._queue_key,
            self._processing_key,
            timeout=timeout_sec or 0,
            source="RIGHT",
            destination="LEFT",
        )

        if raw_message is None:
            return None

        message = WebhookQueueMessage.model_validate_json(raw_message)
        await self._update_queue_metrics()
        logger.debug(
            "message reserved",
            extra={
                "event": "message_reserved",
                "message_id": message.message_id,
                "kind": message.kind,
                "run_type": message.run_type.value,
                "attempts": message.attempts,
            },
        )
        return message, raw_message

    async def ack(self, raw_message: str) -> None:
        """
        Acknowledge successful processing of a message.

        Args:
            raw_message: Raw JSON of the message to remove from processing.
        """

        await self._redis.lrem(self._processing_key, 1, raw_message)
        await self._update_queue_metrics()
        logger.debug("message acknowledged", extra={"event": "message_acked"})

    async def fail(self, message: WebhookQueueMessage, raw_message: str, error: str) -> None:
        """
        Handle a failed message by either requeuing or moving to the dead-letter queue.

        Args:
            message: The message that failed.
            raw_message: Raw JSON of the message.
            error: Error message describing the failure.
        """

        # Use pipeline for atomic operations
        pipe = self._redis.pipeline()
        pipe.lrem(self._processing_key, 1, raw_message)
        message.attempts += 1
        message.last_error = error[:1000]  # Truncate to 1000 chars

        if message.attempts >= self._max_attempts:
            pipe.lpush(self._dlq_key, message.model_dump_json())
            logger.warning(
                "message failed permanently",
                extra={
                    "event": "message_failed_permanently",
                    "message_id": message.message_id,
                    "kind": message.kind,
                    "run_type": message.run_type.value,
                    "attempts": message.attempts,
                    "error": error,
                },
            )
        else:
            pipe.lpush(self._queue_key, message.model_dump_json())
            logger.warning(
                "message failed temporarily",
                extra={
                    "event": "message_failed_temporarily",
                    "message_id": message.message_id,
                    "kind": message.kind,
                    "run_type": message.run_type.value,
                    "attempts": message.attempts,
                    "error": error,
                },
            )
        await pipe.execute()
        await self._update_queue_metrics()

    async def close(self) -> None:
        """Close the Redis connection."""
        await self._redis.aclose()

    async def _update_queue_metrics(self) -> None:
        """Update Prometheus metrics for queue depths."""
        try:
            pending_count = await self._redis.llen(self._queue_key)
            processing_count = await self._redis.llen(self._processing_key)
            dlq_count = await self._redis.llen(self._dlq_key)
            
            QUEUE_DEPTH.labels(queue="pending").set(pending_count)
            QUEUE_DEPTH.labels(queue="processing").set(processing_count)
            QUEUE_DEPTH.labels(queue="dlq").set(dlq_count)
        except Exception as e:
            logger.warning(f"Failed to update queue metrics: {e}")