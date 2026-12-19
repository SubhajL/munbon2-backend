import {
  DeleteMessageCommand,
  GetQueueAttributesCommand,
  type Message,
} from '@aws-sdk/client-sqs';
import type { Logger } from 'pino';
import type { TimescaleRepository } from '../repository/timescale.repository';
import type { DualWriteRepository } from '../repository/dual-write.repository';
import { processIncomingData } from './sqs-processor';

export type ConsumerRuntimeStats = {
  messagesReceived: number;
  messagesProcessed: number;
  messagesFailed: number;
  lastMessageTime: string | null;
  startTime: string;
  sensorTypes: Record<string, number>;
  sensorIds: Set<string>;
  errors: { timestamp: string; error: string }[];
  isHealthy: boolean;
  lastHealthCheck: string;
};

export type SqsSenderLike = {
  send: (command: any) => Promise<any>;
};

export type SqsMessageDeps = {
  sqsClient: SqsSenderLike;
  queueUrl: string;
  repo: TimescaleRepository | DualWriteRepository;
  logger: Logger;
  stats: ConsumerRuntimeStats;
  onProcessed?: (telemetryData: Record<string, any>, processingTimeMs: number) => void;
};

export type ConsumerHealthDeps = {
  sqsClient: SqsSenderLike;
  queueUrl: string;
  repo: Pick<TimescaleRepository, 'query'>;
  logger: Logger;
  stats: ConsumerRuntimeStats;
};

function recordConsumerError(stats: ConsumerRuntimeStats, error: unknown): void {
  stats.messagesFailed++;
  stats.errors.push({
    timestamp: new Date().toISOString(),
    error: error instanceof Error ? error.message : String(error),
  });
  if (stats.errors.length > 100) {
    stats.errors.shift();
  }
}

export async function processSqsMessage(
  message: Message,
  deps: SqsMessageDeps
): Promise<{ acknowledged: boolean; error?: unknown }> {
  const { sqsClient, queueUrl, repo, logger, stats, onProcessed } = deps;

  if (!message.Body || !message.Body.trim()) {
    const err = new Error('SQS message missing or empty Body');
    logger.error({ messageId: message.MessageId }, err.message);
    recordConsumerError(stats, err);
    return { acknowledged: false, error: err };
  }

  let telemetryData: Record<string, any>;
  try {
    const parsed: unknown = JSON.parse(message.Body);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('SQS message Body must be a JSON object');
    }
    telemetryData = parsed as Record<string, any>;
  } catch (error) {
    logger.error({ error, messageId: message.MessageId }, 'Invalid SQS message JSON payload; leaving message unacknowledged');
    recordConsumerError(stats, error);
    return { acknowledged: false, error };
  }

  const startTime = Date.now();
  stats.messagesReceived++;

  try {
    await processIncomingData(repo, telemetryData, logger);
  } catch (error) {
    logger.error({ error, messageId: message.MessageId }, 'Failed required persistence for SQS message; leaving message unacknowledged');
    recordConsumerError(stats, error);
    return { acknowledged: false, error };
  }

  // Non-critical post-persistence hooks MUST NOT prevent acknowledging persisted telemetry
  try {
    stats.messagesProcessed++;
    stats.lastMessageTime = new Date().toISOString();
    const sensorTypeKey = typeof telemetryData.sensorType === 'string' ? telemetryData.sensorType : 'unknown';
    stats.sensorTypes[sensorTypeKey] = (stats.sensorTypes[sensorTypeKey] || 0) + 1;
    if (onProcessed) {
      onProcessed(telemetryData, Date.now() - startTime);
    } else if (typeof telemetryData.sensorId === 'string' && telemetryData.sensorId) {
      stats.sensorIds.add(telemetryData.sensorId);
    }
  } catch (postError) {
    logger.warn({ error: postError, messageId: message.MessageId }, 'Non-critical post-persistence hook failed after durable write');
  }

  if (!message.ReceiptHandle) {
    logger.warn({ messageId: message.MessageId }, 'SQS message missing ReceiptHandle; cannot acknowledge');
    return { acknowledged: false };
  }

  try {
    await sqsClient.send(new DeleteMessageCommand({
      QueueUrl: queueUrl,
      ReceiptHandle: message.ReceiptHandle,
    }));
    logger.debug({ messageId: message.MessageId }, 'Deleted message from SQS after confirmed persistence');
    return { acknowledged: true };
  } catch (deleteError) {
    logger.error(
      { error: deleteError, messageId: message.MessageId },
      'Failed to delete persisted SQS message; relying on idempotent redelivery'
    );
    stats.errors.push({
      timestamp: new Date().toISOString(),
      error: deleteError instanceof Error ? deleteError.message : String(deleteError),
    });
    if (stats.errors.length > 100) {
      stats.errors.shift();
    }
    return { acknowledged: false, error: deleteError };
  }
}

export async function checkConsumerHealth(deps: ConsumerHealthDeps): Promise<boolean> {
  const { sqsClient, queueUrl, repo, logger, stats } = deps;

  if (!queueUrl || !queueUrl.trim()) {
    stats.isHealthy = false;
    stats.lastHealthCheck = new Date().toISOString();
    logger.error('Health check failed: SQS_QUEUE_URL is not configured');
    return false;
  }

  try {
    await repo.query('SELECT 1');

    // Read-only queue probe: never dequeue messages via ReceiveMessageCommand in health checks
    await sqsClient.send(new GetQueueAttributesCommand({
      QueueUrl: queueUrl,
      AttributeNames: ['QueueArn'],
    }));

    stats.isHealthy = true;
    stats.lastHealthCheck = new Date().toISOString();
    return true;
  } catch (error) {
    stats.isHealthy = false;
    stats.lastHealthCheck = new Date().toISOString();
    logger.error({ error }, 'Health check failed');
    return false;
  }
}
