DO $$
DECLARE
    tbl TEXT;
    has_rows BOOLEAN;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'ros_gis.contract_idempotency_keys',
        'ros_gis.delivery_observations',
        'ros_gis.allocation_records',
        'ros_gis.demand_records'
    ]
    LOOP
        IF to_regclass(tbl) IS NOT NULL THEN
            EXECUTE format('LOCK TABLE %s IN ACCESS EXCLUSIVE MODE', tbl);
            EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s LIMIT 1)', tbl)
                INTO has_rows;
            IF has_rows THEN
                RAISE EXCEPTION
                    'cannot roll back 0003_demand_contract_tables while demand contract rows exist';
            END IF;
        END IF;
    END LOOP;
END
$$;

DROP TABLE IF EXISTS ros_gis.contract_idempotency_keys;
DROP TABLE IF EXISTS ros_gis.delivery_observations;
DROP TABLE IF EXISTS ros_gis.allocation_records;
DROP TABLE IF EXISTS ros_gis.demand_records;
