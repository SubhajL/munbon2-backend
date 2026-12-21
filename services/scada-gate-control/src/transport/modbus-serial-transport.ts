/**
 * Real Modbus TCP transport backed by `modbus-serial`. Maps each gate's
 * configured points onto Modbus function codes:
 *   - gateLevel: read holding register (0x03)
 *   - horn/doorSw/gateCf: contiguous 3-coil read (0x01) decoded by offset when
 *     max - min === 2, or 3 individual single-coil reads otherwise
 *   - opGate: write single register (0x06)
 *   - horn/gateCf: write single coil (0x05)
 * Addresses are used as-is (no -1 offset), per the spec.
 *
 * Socket lifecycle: gates sharing a normalized (host, port) can share one
 * `SharedModbusEndpoint` owning a single lazy TCP client, a reentrant Mutex,
 * and an idempotent draining close(). Before every operation under lock, both
 * `setID(unitId)` and `setTimeout(timeoutMs)` are applied for the caller gate.
 */
import ModbusRTU from 'modbus-serial';
import { DEFAULT_GATE_REGISTERS, REGISTERS, type GateRegisterMap } from '../domain/registers';
import { Mutex } from './mutex';
import type { ModbusTransport, PointReads } from './types';

export type ModbusConnectionConfig = {
  readonly host: string;
  readonly port: number;
  readonly unitId: number;
  readonly timeoutMs: number;
};

/** The slice of modbus-serial's client we use. Seam for deterministic tests. */
export interface ModbusClientLike {
  connectTCP(host: string, options: { port: number }): Promise<void>;
  setID(id: number): void;
  setTimeout(ms: number): void;
  readHoldingRegisters(address: number, length: number): Promise<{ data: number[] }>;
  readCoils(address: number, length: number): Promise<{ data: boolean[] }>;
  writeRegister(address: number, value: number): Promise<unknown>;
  writeCoil(address: number, value: boolean): Promise<unknown>;
  close(callback: () => void): void;
  destroy(callback: () => void): void;
}

export type ModbusClientFactory = () => ModbusClientLike;

const COIL_BLOCK_START = REGISTERS.Horn.address; // 15 -> [Horn(15), Door_SW(16), GateCF(17)]
const COIL_BLOCK_LENGTH = 3;

/** Pure: fold a holding-register read + default coil-block read into the four points. */
export function mapPointReads(
  gateData: number[],
  coilData: boolean[],
  registers: GateRegisterMap = DEFAULT_GATE_REGISTERS,
  coilBlockStart: number = COIL_BLOCK_START,
): PointReads {
  const gateLevel = gateData[0];
  if (gateLevel === undefined || coilData.length < COIL_BLOCK_LENGTH) {
    throw new Error('short Modbus read');
  }
  const hornBit = coilData[registers.horn - coilBlockStart];
  const doorBit = coilData[registers.doorSw - coilBlockStart];
  const gateCfBit = coilData[registers.gateCf - coilBlockStart];
  if (hornBit === undefined || doorBit === undefined || gateCfBit === undefined) {
    throw new Error('short Modbus read');
  }
  return {
    gateLevel,
    horn: hornBit ? 1 : 0,
    doorSw: doorBit ? 1 : 0,
    gateCf: gateCfBit ? 1 : 0,
  };
}

/**
 * Shared TCP endpoint for 1..N gates on the same normalized (host, port).
 * Owns one lazy socket, a context-reentrant Mutex, and idempotent drain-on-close.
 */
export class SharedModbusEndpoint {
  public readonly mutex = new Mutex();
  private client: ModbusClientLike | null = null;
  private closed = false;

  constructor(
    private readonly address: { readonly host: string; readonly port: number },
    private readonly createClient: ModbusClientFactory = () => new ModbusRTU(),
  ) {}

  private async connectWithTimeout(client: ModbusClientLike, timeoutMs: number): Promise<void> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error('Modbus connect timeout')), timeoutMs);
      timer.unref?.();
    });
    try {
      await Promise.race([
        client.connectTCP(this.address.host, { port: this.address.port }),
        timeout,
      ]);
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  private async ensureClient(timeoutMs: number): Promise<ModbusClientLike> {
    if (this.closed) {
      throw new Error('Modbus transport closed');
    }
    if (this.client) return this.client;
    const client = this.createClient();
    try {
      await this.connectWithTimeout(client, timeoutMs);
    } catch (error) {
      await new Promise<void>((resolve) => client.destroy(() => resolve()));
      throw error;
    }
    if (this.closed) {
      await new Promise<void>((resolve) => client.destroy(() => resolve()));
      throw new Error('Modbus transport closed');
    }
    this.client = client;
    return client;
  }

  private async destroyClient(): Promise<void> {
    const client = this.client;
    this.client = null;
    if (client) {
      await new Promise<void>((resolve) => client.destroy(() => resolve()));
    }
  }

  async connectAndRun<T>(
    unitId: number,
    timeoutMs: number,
    fn: (client: ModbusClientLike) => Promise<T>,
  ): Promise<T> {
    return this.mutex.run(async () => {
      const client = await this.ensureClient(timeoutMs);
      try {
        client.setID(unitId);
        client.setTimeout(timeoutMs);
        return await fn(client);
      } catch (error) {
        await this.destroyClient();
        throw error;
      }
    });
  }

  async close(): Promise<void> {
    await this.mutex.run(async () => {
      if (this.closed) return;
      this.closed = true;
      await this.destroyClient();
    });
  }
}

export class ModbusSerialTransport implements ModbusTransport {
  private readonly endpoint: SharedModbusEndpoint;

  constructor(
    private readonly config: ModbusConnectionConfig,
    createClient: ModbusClientFactory = () => new ModbusRTU(),
    private readonly registers: GateRegisterMap = DEFAULT_GATE_REGISTERS,
    sharedEndpoint?: SharedModbusEndpoint,
  ) {
    this.endpoint =
      sharedEndpoint ??
      new SharedModbusEndpoint({ host: config.host, port: config.port }, createClient);
  }

  get mutex(): Mutex {
    return this.endpoint.mutex;
  }

  async connect(): Promise<void> {
    await this.endpoint.connectAndRun(
      this.config.unitId,
      this.config.timeoutMs,
      async () => undefined,
    );
  }

  async readAll(): Promise<PointReads> {
    const { gateLevel, horn, doorSw, gateCf } = this.registers;
    const minCoil = Math.min(horn, doorSw, gateCf);
    const maxCoil = Math.max(horn, doorSw, gateCf);

    const distinctCoils = new Set([horn, doorSw, gateCf]).size === COIL_BLOCK_LENGTH;

    return this.endpoint.connectAndRun(
      this.config.unitId,
      this.config.timeoutMs,
      async (client) => {
        const gate = await client.readHoldingRegisters(gateLevel, 1);
        if (distinctCoils && maxCoil - minCoil === 2) {
          const coils = await client.readCoils(minCoil, COIL_BLOCK_LENGTH);
          return mapPointReads(gate.data, coils.data, this.registers, minCoil);
        }
        const gateRaw = gate.data[0];
        const hornRead = await client.readCoils(horn, 1);
        const doorRead = await client.readCoils(doorSw, 1);
        const gateCfRead = await client.readCoils(gateCf, 1);
        if (
          gateRaw === undefined ||
          hornRead.data.length < 1 ||
          doorRead.data.length < 1 ||
          gateCfRead.data.length < 1
        ) {
          throw new Error('short Modbus read');
        }
        return {
          gateLevel: gateRaw,
          horn: hornRead.data[0] ? 1 : 0,
          doorSw: doorRead.data[0] ? 1 : 0,
          gateCf: gateCfRead.data[0] ? 1 : 0,
        };
      },
    );
  }

  async writeHoldingRegister(address: number, value: number): Promise<void> {
    await this.endpoint.connectAndRun(this.config.unitId, this.config.timeoutMs, async (client) => {
      await client.writeRegister(address, value);
    });
  }

  async writeCoil(address: number, value: boolean): Promise<void> {
    await this.endpoint.connectAndRun(this.config.unitId, this.config.timeoutMs, async (client) => {
      await client.writeCoil(address, value);
    });
  }

  async close(): Promise<void> {
    await this.endpoint.close();
  }
}
