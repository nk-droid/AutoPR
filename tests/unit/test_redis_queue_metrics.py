import asyncio
import pytest
from unittest.mock import AsyncMock, patch

from infra.redis.webhook_queue import RedisWebhookQueue


def test_emit_queue_depth_metrics():
    async def run_test():
        # Create a mock Redis client
        mock_redis = AsyncMock()
        mock_redis.llen = AsyncMock(side_effect=[5, 3, 1])  # pending, processing, dlq counts
        
        # Create a RedisWebhookQueue instance with the mock Redis
        queue = RedisWebhookQueue(
            redis_client=mock_redis,
            queue_key="queue",
            processing_key="processing",
            dlq_key="dlq",
            max_attempts=3,
        )
        
        # Patch the QUEUE_DEPTH gauge to capture the set calls
        with patch('infra.redis.webhook_queue.QUEUE_DEPTH') as mock_gauge:
            # Call the method under test
            await queue.emit_queue_depth_metrics()
            
            # Verify the Redis calls
            assert mock_redis.llen.call_count == 3
            mock_redis.llen.assert_any_call("queue")
            mock_redis.llen.assert_any_call("processing")
            mock_redis.llen.assert_any_call("dlq")
            
            # Verify the gauge set calls
            assert mock_gauge.labels.call_count == 3
            mock_gauge.labels.assert_any_call(queue="pending")
            mock_gauge.labels.assert_any_call(queue="processing")
            mock_gauge.labels.assert_any_call(queue="dlq")
            
            # Verify the set calls on the labeled gauges
            pending_gauge = mock_gauge.labels.return_value
            assert pending_gauge.set.call_count == 3
            pending_gauge.set.assert_any_call(5)  # pending count
            pending_gauge.set.assert_any_call(3)  # processing count
            pending_gauge.set.assert_any_call(1)   # dlq count
    
    asyncio.run(run_test())