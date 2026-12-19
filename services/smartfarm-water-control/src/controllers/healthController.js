const { execFile } = require('child_process');
const { promisify } = require('util');
const logger = require('../utils/logger');

const execFileAsync = promisify(execFile);

class HealthController {
  constructor(services) {
    this.repository = services.timescaleRepository;
    this.configRepository = services.configRepository;
    this.processProbe = services.processProbe || null;
  }

  async checkHealth(req, res) {
    try {
      const database = await this.checkDatabase();
      const healthy = database.connected && (!database.configDb || database.configDb.connected);
      const health = {
        status: healthy ? 'healthy' : 'degraded',
        timestamp: new Date().toISOString(),
        app: {
          uptime: process.uptime(),
          memory: process.memoryUsage(),
          pid: process.pid
        },
        workers: await this.checkWorkers(),
        database
      };

      res.status(healthy ? 200 : 503).json(health);
    } catch (error) {
      logger.error({ error }, 'Health check failed');
      res.status(500).json({
        status: 'unhealthy',
        error: 'HEALTH_CHECK_FAILED'
      });
    }
  }

  async checkWorkers() {
    try {
      const stdout = this.processProbe
        ? await this.processProbe()
        : (await execFileAsync('ps', ['ax', '-o', 'pid=,command='], { timeout: 2000 })).stdout;

      const lines = String(stdout || '')
        .split('\n')
        .map((line) => line.trim())
        .filter(Boolean);

      const findWorker = (marker) => {
        const pattern = new RegExp(`(?:^|[\\s/])${marker}\\.js(?:\\s|$)`);
        const match = lines.find((line) => pattern.test(line));
        if (!match) return { running: false, pid: null };
        const pid = parseInt(match.split(/\s+/)[0], 10);
        return { running: true, pid: Number.isInteger(pid) ? pid : null };
      };

      return {
        supervisor: findWorker('start-smartfarm-workers'),
        zipWatcher: findWorker('start-zip-watcher'),
        waterLevelListener: findWorker('run-waterlevel-listener'),
        listenWorker: findWorker('listen-worker')
      };
    } catch (error) {
      logger.warn({ error }, 'Worker process probe failed');
      return {
        supervisor: { running: false, pid: null, error: 'WORKER_PROBE_FAILED' },
        zipWatcher: { running: false, pid: null, error: 'WORKER_PROBE_FAILED' },
        waterLevelListener: { running: false, pid: null, error: 'WORKER_PROBE_FAILED' },
        listenWorker: { running: false, pid: null, error: 'WORKER_PROBE_FAILED' }
      };
    }
  }

  async checkDatabase() {
    const result = {
      connected: false,
      configDb: null
    };

    try {
      const res = await this.repository.pool.query('SELECT NOW()');
      result.connected = true;
      result.timestamp = res.rows[0]?.now || null;
    } catch (error) {
      logger.error({ error }, 'TimescaleDB health probe failed');
      result.error = 'TIMESCALE_UNAVAILABLE';
    }

    if (this.configRepository && this.configRepository.pool) {
      try {
        const cfgRes = await this.configRepository.pool.query('SELECT NOW()');
        result.configDb = {
          connected: true,
          timestamp: cfgRes.rows[0]?.now || null
        };
      } catch (error) {
        logger.error({ error }, 'Config DB health probe failed');
        result.configDb = {
          connected: false,
          error: 'CONFIG_DB_UNAVAILABLE'
        };
      }
    }

    return result;
  }

  async getSensorData(req, res) {
    try {
      const { date, sensorType } = req.query;

      if (!date || !sensorType) {
        return res.status(400).json({
          error: 'Missing required parameters: date, sensorType'
        });
      }

      if (!['moisture', 'water_level'].includes(sensorType)) {
        return res.status(400).json({
          error: 'Invalid sensorType. Must be moisture or water_level'
        });
      }

      if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date.trim())) {
        return res.status(400).json({
          error: 'Invalid date parameter'
        });
      }
      const targetDate = new Date(`${date.trim()}T00:00:00.000Z`);
      if (Number.isNaN(targetDate.getTime())) {
        return res.status(400).json({
          error: 'Invalid date parameter'
        });
      }
      const nextDate = new Date(targetDate);
      nextDate.setDate(nextDate.getDate() + 1);

      const tableName =
        sensorType === 'moisture'
          ? 'moisture_readings'
          : 'water_level_readings';
      const valueColumn =
        sensorType === 'moisture' ? 'moisture_surface_pct' : 'level_cm';

      const query = `
        SELECT 
          sensor_id,
          time,
          ${valueColumn} as value,
          location_lat as lat,
          location_lng as lng
        FROM public.${tableName}
        WHERE time >= $1 AND time < $2
        ORDER BY time ASC
      `;

      const result = await this.repository.pool.query(query, [
        targetDate,
        nextDate
      ]);

      res.json({
        date: date,
        sensorType: sensorType,
        count: result.rows.length,
        data: result.rows
      });
    } catch (error) {
      logger.error({ error }, 'Failed to fetch sensor data');
      res.status(500).json({
        error: 'SENSOR_DATA_QUERY_FAILED'
      });
    }
  }
}

module.exports = { HealthController };
