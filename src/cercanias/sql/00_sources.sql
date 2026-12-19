-- Raw (bronze) views over the Parquet landing zone are created by
-- pipeline.create_raw_views(): one view per feed (raw_trip_updates,
-- raw_vehicle_positions, raw_alerts), or an empty typed table when a feed has
-- no files yet. Kept here as documentation of the source contract.
SELECT 1;
