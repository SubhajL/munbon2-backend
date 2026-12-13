import { Pool } from 'pg';
import * as dotenv from 'dotenv';

dotenv.config();

const requiredHost = (primary: string, fallback: string): string => {
  const value = [process.env[primary], process.env[fallback]].find(
    (candidate): candidate is string =>
      typeof candidate === 'string' && candidate.trim() !== ''
  );
  if (!value) {
    throw new Error(`${primary} or ${fallback} must be set`);
  }
  return value.trim();
};

// TimescaleDB on EC2 for sensor data (consolidated to port 5432)
export const timescalePool = new Pool({
  host: requiredHost('TIMESCALE_HOST', 'EC2_HOST'),
  port: parseInt(process.env.TIMESCALE_PORT || '5432'),
  database: process.env.TIMESCALE_DB || 'postgres',
  user: process.env.TIMESCALE_USER || 'postgres',
  password: process.env.TIMESCALE_PASSWORD || (() => { throw new Error('TIMESCALE_PASSWORD env var is required (hardcoded default removed; SEC remediation)'); })(),
  max: 20,
  idleTimeoutMillis: 30000,
  connectionTimeoutMillis: 2000,
});

// PostGIS on EC2 for zone/section data (consolidated to port 5432)
export const postgisPool = new Pool({
  host: requiredHost('POSTGIS_HOST', 'EC2_HOST'),
  port: parseInt(process.env.POSTGIS_PORT || '5432'),
  database: process.env.POSTGIS_DB || 'postgres',
  user: process.env.POSTGIS_USER || 'postgres',
  password: process.env.POSTGIS_PASSWORD || (() => { throw new Error('POSTGIS_PASSWORD env var is required (hardcoded default removed; SEC remediation)'); })(),
  max: 20,
  idleTimeoutMillis: 30000,
  connectionTimeoutMillis: 2000,
});

// Test connections
export async function testConnections() {
  try {
    await timescalePool.query('SELECT NOW()');
    console.log('✅ TimescaleDB connection successful');
    
    await postgisPool.query('SELECT NOW()');
    console.log('✅ PostGIS connection successful');
  } catch (error) {
    console.error('❌ Database connection failed:', error);
    throw error;
  }
}