import { DeleteMessageCommand, GetQueueAttributesCommand, ReceiveMessageCommand, type Message } from '@aws-sdk/client-sqs';
import type { Logger } from 'pino';
import {
  checkConsumerHealth,
  processSqsMessage,
  type ConsumerRuntimeStats,
} from './sqs-consumer.service';

const makeLogger = (): Logger => ({
  info: jest.fn(),
  warn: jest.fn(),
  error: jest.fn(),
  debug: jest.fn(),
} as unknown as Logger);

const makeStats = (): ConsumerRuntimeStats => ({
  messagesReceived: 0,
  messagesProcessed: 0,
  messagesFailed: 0,
  lastMessageTime: null,
  startTime: '2026-12-19T00:00:00.000Z',
  sensorTypes: {},
  sensorIds: new Set<string>(),
  errors: [],
  isHealthy: false,
  lastHealthCheck: '2026-12-19T00:00:00.000Z',
});

const makeRepo = () => ({
  query: jest.fn().mockResolvedValue({ rows: [{ '?column?': 1 }] }),
  updateSensorRegistry: jest.fn().mockResolvedValue(undefined),
  saveSensorReading: jest.fn().mockResolvedValue(undefined),
  saveWaterLevelReading: jest.fn().mockResolvedValue(undefined),
  saveMoistureReading: jest.fn().mockResolvedValue(undefined),
  addLocationHistory: jest.fn().mockResolvedValue(undefined),
});

describe('sqs-consumer.service (SEN-ACK & non-destructive health check)', () => {
  const queueUrl = 'https://sqs.ap-southeast-1.amazonaws.com/123456789012/test-queue';

  describe('processSqsMessage', () => {
    test.each([
      ['missing Body', { MessageId: 'm1', ReceiptHandle: 'rh1' }],
      ['empty Body', { MessageId: 'm2', ReceiptHandle: 'rh2', Body: '   ' }],
      ['invalid JSON', { MessageId: 'm3', ReceiptHandle: 'rh3', Body: '{bad-json' }],
      ['JSON array', { MessageId: 'm4', ReceiptHandle: 'rh4', Body: '[]' }],
      ['JSON null', { MessageId: 'm5', ReceiptHandle: 'rh5', Body: 'null' }],
      ['JSON string', { MessageId: 'm6', ReceiptHandle: 'rh6', Body: '"hello"' }],
      [
        'unknown sensorType',
        {
          MessageId: 'm7',
          ReceiptHandle: 'rh7',
          Body: JSON.stringify({
            sensorType: 'mystery-sensor',
            sensorId: 'X-1',
            timestamp: '2026-12-19T00:00:00.000Z',
            data: { value: 1 },
          }),
        },
      ],
    ])('does NOT delete SQS message on %s', async (_label, message) => {
      const sqsClient = { send: jest.fn().mockResolvedValue({}) };
      const repo = makeRepo();
      const stats = makeStats();

      const result = await processSqsMessage(message as Message, {
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(result.acknowledged).toBe(false);
      expect(sqsClient.send).not.toHaveBeenCalled();
      expect(stats.messagesFailed).toBe(1);
    });

    test('does NOT delete SQS message on partial persistence failure', async () => {
      const sqsClient = { send: jest.fn().mockResolvedValue({}) };
      const repo = makeRepo();
      repo.saveWaterLevelReading.mockRejectedValueOnce(new Error('DB write failed'));
      const stats = makeStats();

      const message: Message = {
        MessageId: 'm-partial',
        ReceiptHandle: 'rh-partial',
        Body: JSON.stringify({
          sensorType: 'water-level',
          sensorId: 'AWD-0001',
          timestamp: '2026-12-19T00:00:00.000Z',
          data: { level: 12, voltage: 390, RSSI: -70, timestamp: 1753790586 },
        }),
      };

      const result = await processSqsMessage(message, {
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(result.acknowledged).toBe(false);
      expect(repo.saveSensorReading).toHaveBeenCalledTimes(1);
      expect(repo.saveWaterLevelReading).toHaveBeenCalledTimes(1);
      expect(sqsClient.send).not.toHaveBeenCalled();
      expect(stats.messagesFailed).toBe(1);
    });

    test.each([0, -40])('acknowledges valid water-level level=%s exactly once', async (level) => {
      const sqsClient = { send: jest.fn().mockResolvedValue({}) };
      const repo = makeRepo();
      const stats = makeStats();

      const message: Message = {
        MessageId: `m-wl-${level}`,
        ReceiptHandle: `rh-wl-${level}`,
        Body: JSON.stringify({
          sensorType: 'water-level',
          sensorId: 'AWD-0001',
          timestamp: '2026-12-19T00:00:00.000Z',
          data: { level, voltage: 390, RSSI: -70, timestamp: 1753790586 },
        }),
      };

      const result = await processSqsMessage(message, {
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(result.acknowledged).toBe(true);
      expect(sqsClient.send).toHaveBeenCalledTimes(1);
      expect(sqsClient.send.mock.calls[0][0]).toBeInstanceOf(DeleteMessageCommand);
      expect(stats.messagesProcessed).toBe(1);
    });

    test('still acknowledges exactly once if post-persistence WebSocket emit throws', async () => {
      const sqsClient = { send: jest.fn().mockResolvedValue({}) };
      const repo = makeRepo();
      const stats = makeStats();

      const message: Message = {
        MessageId: 'm-ws',
        ReceiptHandle: 'rh-ws',
        Body: JSON.stringify({
          sensorType: 'water-level',
          sensorId: 'AWD-0001',
          timestamp: '2026-12-19T00:00:00.000Z',
          data: { level: 10, voltage: 390, RSSI: -70 },
        }),
      };

      const result = await processSqsMessage(message, {
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
        onProcessed: () => {
          throw new Error('socket emit exploded');
        },
      });

      expect(result.acknowledged).toBe(true);
      expect(sqsClient.send).toHaveBeenCalledTimes(1);
      expect(sqsClient.send.mock.calls[0][0]).toBeInstanceOf(DeleteMessageCommand);
    });

    test('returns acknowledged=false when ReceiptHandle is missing', async () => {
      const sqsClient = { send: jest.fn().mockResolvedValue({}) };
      const repo = makeRepo();
      const stats = makeStats();

      const result = await processSqsMessage(
        {
          MessageId: 'm-no-rh',
          Body: JSON.stringify({
            sensorType: 'water-level',
            sensorId: 'AWD-0001',
            timestamp: '2026-12-19T00:00:00.000Z',
            data: { level: 10, voltage: 390, RSSI: -70 },
          }),
        },
        {
          sqsClient,
          queueUrl,
          repo: repo as any,
          logger: makeLogger(),
          stats,
        }
      );

      expect(result.acknowledged).toBe(false);
      expect(sqsClient.send).not.toHaveBeenCalled();
    });

    test('catches DeleteMessageCommand failure without aborting batch loop', async () => {
      const sqsClient = {
        send: jest
          .fn()
          .mockRejectedValueOnce(new Error('ReceiptHandleIsInvalid'))
          .mockResolvedValueOnce({}),
      };
      const repo = makeRepo();
      const stats = makeStats();
      const makeWlMsg = (id: string): Message => ({
        MessageId: id,
        ReceiptHandle: `rh-${id}`,
        Body: JSON.stringify({
          sensorType: 'water-level',
          sensorId: 'AWD-0001',
          timestamp: '2026-12-19T00:00:00.000Z',
          data: { level: 10, voltage: 390, RSSI: -70 },
        }),
      });

      const first = await processSqsMessage(makeWlMsg('m1'), {
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });
      const second = await processSqsMessage(makeWlMsg('m2'), {
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(first.acknowledged).toBe(false);
      expect(first.error).toBeInstanceOf(Error);
      expect(second.acknowledged).toBe(true);
      expect(stats.messagesProcessed).toBe(2);
      expect(sqsClient.send).toHaveBeenCalledTimes(2);
    });
  });

  describe('checkConsumerHealth', () => {
    test('uses read-only GetQueueAttributesCommand and never ReceiveMessageCommand', async () => {
      const sqsClient = { send: jest.fn().mockResolvedValue({ Attributes: { QueueArn: 'arn:aws:sqs:test' } }) };
      const repo = makeRepo();
      const stats = makeStats();

      const healthy = await checkConsumerHealth({
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(healthy).toBe(true);
      expect(stats.isHealthy).toBe(true);
      expect(repo.query).toHaveBeenCalledWith('SELECT 1');
      expect(sqsClient.send).toHaveBeenCalledTimes(1);
      const sentCmd = sqsClient.send.mock.calls[0][0];
      expect(sentCmd).toBeInstanceOf(GetQueueAttributesCommand);
      expect(sentCmd).not.toBeInstanceOf(ReceiveMessageCommand);
      expect(sentCmd.input).toEqual({ QueueUrl: queueUrl, AttributeNames: ['QueueArn'] });
    });

    test('fails closed when queueUrl is empty', async () => {
      const sqsClient = { send: jest.fn() };
      const repo = makeRepo();
      const stats = makeStats();
      stats.isHealthy = true;

      const healthy = await checkConsumerHealth({
        sqsClient,
        queueUrl: '  ',
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(healthy).toBe(false);
      expect(stats.isHealthy).toBe(false);
      expect(sqsClient.send).not.toHaveBeenCalled();
    });

    test('marks unhealthy when DB probe fails', async () => {
      const sqsClient = { send: jest.fn() };
      const repo = makeRepo();
      repo.query.mockRejectedValueOnce(new Error('db down'));
      const stats = makeStats();
      stats.isHealthy = true;

      const healthy = await checkConsumerHealth({
        sqsClient,
        queueUrl,
        repo: repo as any,
        logger: makeLogger(),
        stats,
      });

      expect(healthy).toBe(false);
      expect(stats.isHealthy).toBe(false);
      expect(sqsClient.send).not.toHaveBeenCalled();
    });
  });
});
