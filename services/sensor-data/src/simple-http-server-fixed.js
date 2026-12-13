const express = require('express');
const { Pool } = require('pg');
const pino = require('pino');
require('dotenv').config();

const app = express();

// Configure body parsers - order matters!
// First, parse text/plain as text
app.use(express.text({ type: 'text/plain', limit: '10mb' }));
// Then parse application/json
app.use(express.json({ limit: '10mb' }));

const logger = pino({
  transport: {
    target: 'pino-pretty',
    options: { colorize: true }
  }
});

// Database connection to EC2
const dbHost = process.env.DB_HOST;
if (!dbHost || !dbHost.trim()) {
  throw new Error('DB_HOST must be set');
}
const resolvedDbHost = dbHost.trim();
const publicHost = (process.env.EC2_HOST && process.env.EC2_HOST.trim()) || resolvedDbHost;

const dbPool = new Pool({
  host: resolvedDbHost,
  port: parseInt(process.env.DB_PORT || '5432'),
  database: process.env.DB_NAME || 'sensor_data',
  user: process.env.DB_USER || 'postgres',
  password: process.env.DB_PASSWORD || (() => { throw new Error('DB_PASSWORD env var is required (hardcoded default removed; SEC remediation)'); })(),
  max: 10
});

// Middleware to log all incoming requests
app.use((req, res, next) => {
  logger.info({
    method: req.method,
    url: req.url,
    headers: req.headers,
    bodyType: typeof req.body,
    bodyLength: req.body ? (typeof req.body === 'string' ? req.body.length : JSON.stringify(req.body).length) : 0
  }, 'Incoming request');
  next();
});

// Simple HTTP endpoint for moisture data - writes directly to DB
app.post('/api/sensor-data/moisture/:token', async (req, res) => {
  try {
    const { token } = req.params;
    const contentType = req.headers['content-type'] || '';
    let data;
    
    // Handle different content types
    if (contentType.includes('text/plain')) {
      // Parse text body as JSON
      try {
        if (typeof req.body === 'string') {
          data = JSON.parse(req.body);
          logger.info({ 
            contentType,
            originalBodyType: typeof req.body,
            parsedSuccessfully: true 
          }, 'Parsed text/plain as JSON');
        } else {
          // Shouldn't happen with text/plain, but handle it
          data = req.body;
        }
      } catch (parseError) {
        logger.error({ 
          parseError: parseError.message, 
          body: req.body,
          contentType
        }, 'Failed to parse text/plain body as JSON');
        res.status(400).json({
          status: 'error',
          message: 'Invalid JSON in request body',
          error: parseError.message
        });
        return;
      }
    } else {
      // For application/json or other types, use body as-is
      data = req.body;
    }
    
    logger.info({ 
      token, 
      contentType,
      dataType: typeof data,
      data 
    }, 'Received moisture data via HTTP');
    
    // Validate data
    if (!data || typeof data !== 'object') {
      res.status(400).json({
        status: 'error',
        message: 'Invalid data format - expected JSON object'
      });
      return;
    }
    
    // Extract sensor data
    const gatewayId = data.gw_id || data.gateway_id || data.sensor_id;
    const sensors = data.sensor || [];
    const timestamp = new Date();
    const lat = parseFloat(data.gps_lat || data.latitude) || null;
    const lng = parseFloat(data.gps_lng || data.longitude) || null;
    
    // Insert data directly to database using correct column names
    for (const sensor of sensors) {
      // Skip sensors with invalid sensor_id formats (like timestamps)
      if (!sensor.sensor_id || sensor.sensor_id.includes(':')) {
        logger.warn({ 
          sensor_id: sensor.sensor_id,
          gateway_id: gatewayId 
        }, 'Skipping sensor with invalid sensor_id format');
        continue;
      }
      
      const query = `
        INSERT INTO moisture_readings (
          time,
          sensor_id,
          location_lat,
          location_lng,
          moisture_surface_pct,
          moisture_deep_pct,
          temp_surface_c,
          temp_deep_c,
          ambient_humidity_pct,
          ambient_temp_c,
          voltage,
          flood_status,
          quality_score
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
      `;
      
// Use shared hardened utilities
      const { sanitizeMoistureSensor, formatMoistureSensorId, parseNumeric: parseNumShared } = require('./utils/moisture-parse');
      // Retain a local helper for temp of lat/lng using shared to ensure same semantics
      const parseNumeric = (value, min = null, max = null) => parseNumShared(value, min, max);
      
      try {
        // Sanitize moisture fields with clamping for 0..100
        const sanitized = sanitizeMoistureSensor(sensor);
        const sensorId = formatMoistureSensorId(gatewayId, sensor.sensor_id);
        
        await dbPool.query(query, [
          timestamp,
          sensorId,
          lat,
          lng,
          sanitized.moistureSurfacePct,
          sanitized.moistureDeepPct,
          sanitized.tempSurfaceC,
          sanitized.tempDeepC,
          sanitized.ambientHumidityPct,
          sanitized.ambientTempC,
          sanitized.voltage,
          sanitized.floodStatus,
          0.95
        ]);
      } catch (dbError) {
        logger.error({ 
          error: dbError.message,
          sensor_id: sensor.sensor_id,
          gateway_id: gatewayId,
          values: {
            humid_hi: sensor.humid_hi,
            humid_low: sensor.humid_low,
            temp_hi: sensor.temp_hi,
            temp_low: sensor.temp_low,
            sensor_batt: sensor.sensor_batt
          }
        }, 'Failed to insert sensor data');
      }
    }
    
    logger.info({ 
      token, 
      gateway_id: gatewayId,
      sensor_count: sensors.length,
      sample_sensor: sensors[0] ? {
        sensor_id: sensors[0].sensor_id,
        humid_hi: sensors[0].humid_hi,
        humid_low: sensors[0].humid_low,
        temp_hi: sensors[0].temp_hi,
        temp_low: sensors[0].temp_low,
        sensor_batt: sensors[0].sensor_batt
      } : null
    }, 'Wrote to database successfully');
    
    res.status(200).json({ status: 'success', message: 'Data received and saved' });
  } catch (error) {
    logger.error({ error: error.message, stack: error.stack }, 'Failed to process moisture data');
    res.status(500).json({ status: 'error', message: 'Internal server error' });
  }
});

// Health check
app.get('/health', async (req, res) => {
  try {
    // Test database connection
    await dbPool.query('SELECT 1');
    res.status(200).json({ 
      status: 'healthy',
      service: 'moisture-http-endpoint',
      database: 'connected',
      timestamp: new Date().toISOString(),
      ec2_ip: publicHost,
      features: {
        textPlainSupport: true,
        jsonSupport: true
      }
    });
  } catch (error) {
    res.status(503).json({ 
      status: 'unhealthy',
      service: 'moisture-http-endpoint',
      database: 'disconnected',
      error: error.message
    });
  }
});

// Root endpoint for testing
app.get('/', (req, res) => {
  res.status(200).json({ 
    service: 'Munbon Moisture Data Ingestion',
    version: '1.1.0',
    features: {
      acceptsTextPlain: true,
      acceptsJson: true
    },
    endpoints: {
      health: '/health',
      moisture: '/api/sensor-data/moisture/:token'
    },
    database: {
      host: resolvedDbHost,
      port: process.env.DB_PORT || '5432',
      database: process.env.DB_NAME || 'sensor_data'
    }
  });
});

const PORT = parseInt(process.env.HTTP_PORT || '8080');

app.listen(PORT, '0.0.0.0', () => {
  logger.info(`🚀 Moisture HTTP server (v1.1.0) listening on port ${PORT}`);
  logger.info(`📡 Moisture endpoint: http://${publicHost}:${PORT}/api/sensor-data/moisture/munbon-m2m-moisture`);
  logger.info(`🏥 Health check: http://${publicHost}:${PORT}/health`);
  logger.info(`💾 Database: ${resolvedDbHost}:${process.env.DB_PORT || '5432'}`);
  logger.info(`✅ Accepts Content-Type: text/plain and application/json`);
});