-- S6 (collation cases): a Databricks copy of the SQL Server stand-in's rows, with the
-- differences a case-insensitive, trailing-space-insensitive SQL Server hides.
-- Source: recon_fabric_sqltest.dbo.spike_orders (4 rows, collation SQL_Latin1_General_CP1_CI_AS).
--   1 'Customer 1'   -> target 'customer 1'   case-only difference
--   2 'customer 2 '  -> target 'customer 2'   trailing-space difference
--   3 'CUSTOMER 3'   -> same                  no difference
--   4 NULLs          -> same                  NULLs on both sides
--   5 (target only)  'Customer 5'             a real difference, so every run has one
CREATE SCHEMA IF NOT EXISTS sandbox.recon_s6 COMMENT 'Spike S6: SQL Server collation cases';

CREATE OR REPLACE TABLE sandbox.recon_s6.spike_orders_target AS
SELECT order_id,
       CASE order_id WHEN 1 THEN lower(customer)
                     WHEN 2 THEN rtrim(customer)
                     ELSE customer END AS customer,
       amount,
       created_at
FROM recon_fabric_sqltest.dbo.spike_orders
UNION ALL
SELECT 5, 'Customer 5', CAST(5.00 AS DECIMAL(18,2)), TIMESTAMP'2026-12-15 10:00:00';
