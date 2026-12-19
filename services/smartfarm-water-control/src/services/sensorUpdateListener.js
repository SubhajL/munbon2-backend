const { EventEmitter } = require('events');
const { Client } = require('pg');
const logger = require('../utils/logger');

class SensorUpdateListener extends EventEmitter {
  constructor(connectionConfig, config = {}) {
    super();
    this.connectionConfig = connectionConfig;
    this.clientFactory =
      config.clientFactory || ((clientConfig) => new Client(clientConfig));
    this.client = null;
    this.isConnected = false;
    this.isStopped = false;
    this.reconnectDelay = config.reconnectDelay || 5000;
    this.debounceWindow = config.debounceWindow ?? 5000;
    this.heartbeatInterval = config.heartbeatInterval || 30000;
    this.recentNotifications = new Map();
    this.debounceTimeouts = new Map();
    this.heartbeatTimer = null;
    this.reconnectTimeout = null;
  }

  async start(options = {}) {
    if (this.isConnected) {
      return;
    }

    const fromReconnect = options && options.fromReconnect === true;
    const preserveStopped = fromReconnect ? this.isStopped : false;
    if (!fromReconnect) {
      this.isStopped = false;
    }

    let client;
    try {
      client = this.clientFactory({
        ...this.connectionConfig,
        keepAlive: true,
        statement_timeout: 0,
        query_timeout: 0,
        application_name: 'smartfarm-water-control-listener'
      });
      this.client = client;

      client.on('error', this.handleError.bind(this));

      await client.connect();

      if (!preserveStopped && this.isStopped) {
        await this.cleanupClientAsync(client);
        return;
      }

      this.isConnected = true;

      this.clearDebounceMap();

      await client.query('SET idle_session_timeout = 0');
      await client.query('SET idle_in_transaction_session_timeout = 0');

      if (!preserveStopped && this.isStopped) {
        this.isConnected = false;
        await this.cleanupClientAsync(client);
        return;
      }

      await client.query('LISTEN sensor_evaluation_needed');

      if (!preserveStopped && this.isStopped) {
        this.isConnected = false;
        await this.cleanupClientAsync(client);
        return;
      }

      client.on('notification', this.handleNotification.bind(this));

      this.startHeartbeat();

      logger.info(
        'Sensor update listener started (dedicated connection)'
      );
    } catch (error) {
      logger.error({ error }, 'Failed to start sensor update listener');
      this.isConnected = false;
      await this.cleanupClientAsync(client || this.client);
      throw error;
    }
  }

  handleNotification(msg) {
    if (msg.channel !== 'sensor_evaluation_needed') {
      return;
    }

    try {
      const payload = JSON.parse(msg.payload);

      if (!this.validatePayload(payload)) {
        logger.warn({ payload }, 'Invalid notification payload');
        return;
      }

      const notificationKey = `${payload.sensor_id}-${payload.timestamp}`;

      if (this.debounceWindow > 0) {
        if (this.recentNotifications.has(notificationKey)) {
          logger.debug(
            { sensorId: payload.sensor_id },
            'Debounced duplicate notification'
          );
          return;
        }

        this.recentNotifications.set(notificationKey, Date.now());

        const timeoutId = setTimeout(() => {
          this.recentNotifications.delete(notificationKey);
          this.debounceTimeouts.delete(notificationKey);
        }, this.debounceWindow);
        if (typeof timeoutId.unref === 'function') {
          timeoutId.unref();
        }

        this.debounceTimeouts.set(notificationKey, timeoutId);
      }

      const event = {
        sensorId: payload.sensor_id,
        sensorType: payload.sensor_type,
        value: parseFloat(payload.value),
        timestamp: new Date(payload.timestamp)
      };

      logger.info(event, 'Received sensor evaluation notification');
      this.emit('sensor_reading', event);
    } catch (error) {
      logger.error(
        { error, payload: msg.payload },
        'Failed to parse notification'
      );
    }
  }

  validatePayload(payload) {
    return (
      payload &&
      typeof payload.sensor_id === 'string' &&
      typeof payload.sensor_type === 'string' &&
      typeof payload.value !== 'undefined' &&
      payload.sensor_id.length > 0 &&
      payload.sensor_type.length > 0
    );
  }

  handleError(error) {
    logger.error({ error }, 'Sensor update listener connection error');
    this.isConnected = false;

    this.stopHeartbeat();
    this.cleanupClient();

    if (!this.isStopped) {
      this.scheduleReconnect();
    }

    this.emit('error', error);
  }

  cleanupClient() {
    const client = this.client;
    this.client = null;
    if (client) {
      try {
        client.removeAllListeners();
        const maybePromise = client.end();
        if (maybePromise && typeof maybePromise.catch === 'function') {
          maybePromise.catch((error) => {
            logger.debug({ error }, 'Error during async client cleanup');
          });
        }
      } catch (error) {
        logger.debug({ error }, 'Error during client cleanup');
      }
    }
  }

  async cleanupClientAsync(targetClient = null) {
    const client = targetClient || this.client;
    if (client === this.client) {
      this.client = null;
    }
    if (!client) {
      return;
    }
    try {
      client.removeAllListeners();
      if (typeof client.on === 'function') {
        client.on('error', () => {});
      }
      await client.end();
    } catch (error) {
      logger.debug({ error }, 'Error during client cleanup');
    }
  }

  clearDebounceMap() {
    for (const timeoutId of this.debounceTimeouts.values()) {
      clearTimeout(timeoutId);
    }
    this.debounceTimeouts.clear();
    this.recentNotifications.clear();
  }

  startHeartbeat() {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(async () => {
      if (!this.client || !this.isConnected) {
        return;
      }

      try {
        await this.client.query('SELECT 1');
        logger.debug('Listener heartbeat successful');
      } catch (error) {
        logger.warn({ error }, 'Listener heartbeat failed, reconnecting');
        this.handleError(error);
      }
    }, this.heartbeatInterval);
  }

  stopHeartbeat() {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  scheduleReconnect() {
    if (this.isStopped || this.reconnectTimeout) {
      return;
    }

    logger.info(
      { delay: this.reconnectDelay },
      'Scheduling reconnection attempt'
    );

    this.reconnectTimeout = setTimeout(async () => {
      this.reconnectTimeout = null;
      if (!this.isStopped) {
        try {
          await this.start({ fromReconnect: true });
        } catch (error) {
          logger.error({ error }, 'Reconnection attempt failed');
          if (!this.isStopped) {
            this.scheduleReconnect();
          }
        }
      }
    }, this.reconnectDelay);
  }

  async stop() {
    this.isStopped = true;

    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }

    this.stopHeartbeat();
    this.clearDebounceMap();

    const client = this.client;
    const wasConnected = this.isConnected;
    this.client = null;
    this.isConnected = false;

    if (client) {
      try {
        if (wasConnected) {
          await client.query('UNLISTEN sensor_evaluation_needed');
        }
      } catch (error) {
        logger.error({ error }, 'Error unlistening sensor update listener');
      }
      await this.cleanupClientAsync(client);
      logger.info('Sensor update listener stopped');
    }
  }
}

module.exports = { SensorUpdateListener };
