const { WaterPlanningService } = require('../waterPlanningService');

describe('WaterPlanningService (internal daily demand)', () => {
  function makeService({ areaRai, kcValue, et0, effectiveRainfall, maxWeek = 13 }) {
    const repo = {
      saveWaterDemand: jest.fn(),
      getAreaRai: jest.fn(),
      getPlantingDate: jest.fn(),
      getKcFromRosSmartfarm: jest.fn(),
      getEt0FromRosSmartfarm: jest.fn(),
      getEffectiveRainfallFromRosSmartfarm: jest.fn(),
      getPlotConfiguration: jest.fn()
    };
    const configRepo = {
      pool: {
        query: jest.fn(async (sql) => {
          const text = String(sql);
          if (text.includes('SELECT planting_date')) {
            return { rows: [{ planting_date: new Date('2025-06-01') }] };
          }
          if (text.includes('SELECT area_rai')) {
            return { rows: [{ area_rai: areaRai }] };
          }
          if (text.includes('MAX(kc.crop_week)')) {
            return { rows: [{ max_week: maxWeek }] };
          }
          if (text.includes('SELECT kc.kc_value')) {
            return { rows: [{ kc_value: kcValue }] };
          }
          if (text.includes('ros_smartfarm.eto_weekly')) {
            return { rows: [{ v: et0 }] };
          }
          if (text.includes('ros_smartfarm.weekly_effective_rainfall')) {
            return { rows: [{ v: effectiveRainfall }] };
          }
          return { rows: [] };
        })
      },
      schemas: {
        control: 'water_control_smartfarm'
      }
    };
    const svc = new WaterPlanningService({
      timescaleRepository: repo,
      configRepository: configRepo,
      waterPlanningUrl: 'n/a',
      waterPlanningEndpoint: '/n/a',
      timeout: 1000,
      plotConfigs: [{ plotId: 'P1', cropType: 'rice', controlMode: 'MOISTURE', areaRai: 2.5 }]
    });
    return { svc, repo, configRepo };
  }

  test('compute_cropWeek_from_planting_date', async () => {
    const { svc, repo } = makeService({
      areaRai: 2.5,
      kcValue: 1.1,
      et0: 30,
      effectiveRainfall: 0
    });
    const targetDate = new Date('2025-06-29'); // 28 days after 2025-06-01 => week 5

    await svc.calculateDailyDemandInternal('P1', targetDate);

    expect(repo.saveWaterDemand).toHaveBeenCalledTimes(1);
    const arg = repo.saveWaterDemand.mock.calls[0][0];
    expect(arg.plotId).toBe('P1');
    expect(arg.date).toEqual(targetDate);
    // demand_m3 ~ (30*1.1)*2.5*1.6 = 132 m3
    expect(arg.demandCubicMeters).toBeCloseTo(132, 5);
  });

  test('clamp_negative_net_demand_to_zero', async () => {
    const { svc, repo } = makeService({
      areaRai: 2.0,
      kcValue: 0.6,
      et0: 20,
      effectiveRainfall: 500
    });

    await svc.calculateDailyDemandInternal('P2', new Date('2025-06-15'));

    const arg = repo.saveWaterDemand.mock.calls[0][0];
    expect(arg.demandCubicMeters).toBe(0);
  });
});
