import { PoolConfig } from 'pg';
import { Logger } from 'pino';
import { TimescaleRepository } from './timescale.repository';
import { 
  SensorReading, 
  WaterLevelReading, 
  MoistureReading,
  SensorRegistry,
  SensorLocationHistory,
  SensorType
} from '../models/sensor.model';

export interface DualWriteConfig {
  local: PoolConfig;
  ec2: PoolConfig;
  enableDualWrite: boolean;
  failOnEc2Error?: boolean;
  ec2WriteTimeout?: number; // milliseconds
  retryAttempts?: number;
  retryDelay?: number; // milliseconds
}

export interface WriteResult {
  local: { success: boolean; error?: any };
  ec2: { success: boolean; error?: any };
}

export class DualWriteRepository {
  private localRepo: TimescaleRepository;
  private ec2Repo: TimescaleRepository | null = null;
  private config: DualWriteConfig;
  private logger: Logger;

  constructor(config: DualWriteConfig, logger: Logger) {
    this.config = config;
    this.logger = logger.child({ module: 'DualWriteRepository' });
    
    // Always initialize local; lazily instantiate EC2 only when dual-write is enabled
    this.localRepo = new TimescaleRepository(config.local);
    if (config.enableDualWrite) {
      this.ec2Repo = new TimescaleRepository(config.ec2);
    }
  }

  private getOrCreateEc2Repo(): TimescaleRepository {
    if (!this.ec2Repo) {
      this.ec2Repo = new TimescaleRepository(this.config.ec2);
    }
    return this.ec2Repo;
  }

  private shouldFailOnEc2Error(): boolean {
    return this.config.failOnEc2Error !== false;
  }

  async initialize(): Promise<void> {
    this.logger.info('Initializing dual-write repositories...');
    
    // Always initialize local
    await this.localRepo.initialize();
    this.logger.info('Local repository initialized');
    
    // Initialize EC2 if dual-write is enabled
    if (this.config.enableDualWrite) {
      const ec2Repo = this.getOrCreateEc2Repo();
      try {
        await ec2Repo.query('SELECT 1');
        // Read-only verification on EC2 (avoid DDL/SHARE locks or 42501 owner errors at startup)
        await ec2Repo.verifyIdempotentIndexes();
        this.logger.info('EC2 repository connection and idempotent indexes verified');
      } catch (error) {
        this.logger.error({ error }, 'Failed to initialize EC2 repository');
        if (this.shouldFailOnEc2Error()) {
          throw error;
        }
      }
    }
  }

  private async runWithEc2Timeout<T>(operation: () => Promise<T>): Promise<T> {
    const timeoutMs = this.config.ec2WriteTimeout || 5000;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const writePromise = operation();
    // Prevent unhandledRejection if the underlying query rejects after the timeout wins the race
    writePromise.catch(() => undefined);
    try {
      const timeoutPromise = new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error('EC2 write timeout')), timeoutMs);
      });
      return await Promise.race([writePromise, timeoutPromise]);
    } finally {
      if (timer !== undefined) {
        clearTimeout(timer);
      }
    }
  }

  // Helper method for dual writes with retry logic
  private async ensureSensorRegistered(
    sensorId: string,
    sensorType: SensorType,
    lastSeen?: Date
  ): Promise<void> {
    // Only ensure registration for EC2 if dual-write is enabled
    if (!this.config.enableDualWrite || !sensorId) {
      return;
    }

    try {
      const ec2Repo = this.getOrCreateEc2Repo();
      const sensorRegistry: Partial<SensorRegistry> = {
        sensorId: sensorId,
        sensorType,
        ...(lastSeen ? { lastSeen } : {}),
        metadata: {},
        isActive: true
      };

      await this.runWithEc2Timeout(() => ec2Repo.updateSensorRegistry(sensorRegistry));
    } catch (error) {
      // Log and surface only if the subsequent write fails closed (FK/connection).
      this.logger.debug({ sensorId, sensorType, error }, 
        'Sensor registration update for EC2 failed prior to write');
    }
  }

  private async dualWrite<T>(
    operation: string,
    writeFunc: (repo: TimescaleRepository) => Promise<T>
  ): Promise<WriteResult> {
    const result: WriteResult = {
      local: { success: false },
      ec2: { success: false }
    };

    // Always write to local first; fail closed on local failure
    try {
      await writeFunc(this.localRepo);
      result.local.success = true;
      this.logger.debug({ operation }, 'Local write successful');
    } catch (error) {
      result.local.error = error;
      this.logger.error({ error, operation }, 'Local write failed');
      throw error;
    }

    // Write to EC2 if enabled and local succeeded
    if (this.config.enableDualWrite) {
      const ec2Repo = this.getOrCreateEc2Repo();
      const maxAttempts = this.config.retryAttempts || 3;
      const retryDelay = this.config.retryDelay || 1000;

      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        try {
          await this.runWithEc2Timeout(() => writeFunc(ec2Repo));

          result.ec2.success = true;
          this.logger.debug({ operation, attempt }, 'EC2 write successful');
          break;
        } catch (error) {
          result.ec2.error = error;
          this.logger.warn({ 
            error, 
            operation, 
            attempt, 
            maxAttempts 
          }, 'EC2 write failed');

          if (attempt < maxAttempts) {
            await new Promise(resolve => setTimeout(resolve, retryDelay * attempt));
          }
        }
      }

      if (!result.ec2.success) {
        this.logger.error({ 
          operation, 
          error: result.ec2.error 
        }, 'EC2 write failed after all retries');
        if (this.shouldFailOnEc2Error()) {
          throw new Error(
            `EC2 write failed for ${operation} after ${maxAttempts} attempts: ${
              result.ec2.error instanceof Error ? result.ec2.error.message : String(result.ec2.error)
            }`
          );
        }
      }
    }

    return result;
  }

  // Sensor reading methods
  async saveSensorReading(reading: SensorReading): Promise<WriteResult> {
    await this.ensureSensorRegistered(reading.sensorId, reading.sensorType, reading.timestamp);
    
    return this.dualWrite('saveSensorReading', 
      (repo) => repo.saveSensorReading(reading)
    );
  }

  async saveWaterLevelReading(reading: WaterLevelReading): Promise<WriteResult> {
    await this.ensureSensorRegistered(reading.sensorId, SensorType.WATER_LEVEL, reading.timestamp);
    
    return this.dualWrite('saveWaterLevelReading', 
      (repo) => repo.saveWaterLevelReading(reading)
    );
  }

  async saveMoistureReading(reading: MoistureReading): Promise<WriteResult> {
    await this.ensureSensorRegistered(reading.sensorId, SensorType.MOISTURE, reading.timestamp);
    
    return this.dualWrite('saveMoistureReading', 
      (repo) => repo.saveMoistureReading(reading)
    );
  }

  async updateSensorRegistry(sensor: Partial<SensorRegistry>): Promise<WriteResult> {
    return this.dualWrite('updateSensorRegistry', 
      (repo) => repo.updateSensorRegistry(sensor)
    );
  }

  async addLocationHistory(history: SensorLocationHistory): Promise<WriteResult> {
    return this.dualWrite('addLocationHistory', 
      (repo) => repo.addLocationHistory(history)
    );
  }

  // Read methods - always from local
  async getSensorReadings(
    sensorId: string, 
    startTime: Date, 
    endTime: Date,
    aggregation?: string
  ): Promise<any[]> {
    return this.localRepo.getSensorReadings(sensorId, startTime, endTime, aggregation);
  }

  async getActiveSensors(): Promise<any[]> {
    return this.localRepo.getActiveSensors();
  }

  async getSensorsByLocation(lat: number, lng: number, radiusKm: number): Promise<any[]> {
    return this.localRepo.getSensorsByLocation(lat, lng, radiusKm);
  }

  // Transaction support - local only for now
  async executeInTransaction<T>(
    callback: (client: any) => Promise<T>
  ): Promise<T> {
    return this.localRepo.executeInTransaction(callback);
  }

  // Monitoring methods
  async getWriteStats(): Promise<{
    localWrites: number;
    ec2Writes: number;
    ec2Failures: number;
    dualWriteEnabled: boolean;
  }> {
    // This would ideally be tracked with metrics, but for now return config state
    return {
      localWrites: 0, // Would track this
      ec2Writes: 0,   // Would track this
      ec2Failures: 0, // Would track this
      dualWriteEnabled: this.config.enableDualWrite
    };
  }

  // Utility methods
  async query(text: string, params?: any[]): Promise<any> {
    return this.localRepo.query(text, params);
  }

  async close(): Promise<void> {
    await this.localRepo.close();
    if (this.ec2Repo) {
      await this.ec2Repo.close();
      this.ec2Repo = null;
    }
  }

  // Feature flag control
  enableDualWrite(): void {
    this.config.enableDualWrite = true;
    this.logger.info('Dual-write enabled');
  }

  disableDualWrite(): void {
    this.config.enableDualWrite = false;
    this.logger.info('Dual-write disabled');
  }

  isDualWriteEnabled(): boolean {
    return this.config.enableDualWrite;
  }
}