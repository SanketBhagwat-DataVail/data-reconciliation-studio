-- Spike S8: DBU and list-price cost per spike job run (serverless jobs).
-- system.billing.usage lags several hours; re-run once usage_end_time passes the run times.
-- Jobs: 431388822079704 seed, 473590091722788 datacompy, 620784111251155 lakebridge,
-- 837780312563760 recon-runner (the product's runner: one comparison per run).
SELECT
  CASE u.usage_metadata.job_id
    WHEN '431388822079704' THEN 'seed'
    WHEN '473590091722788' THEN 'datacompy'
    WHEN '620784111251155' THEN 'lakebridge'
    WHEN '837780312563760' THEN 'recon-runner'
  END AS job,
  u.usage_metadata.job_run_id AS run_id,
  u.sku_name,
  round(sum(u.usage_quantity), 3) AS dbu,
  round(sum(u.usage_quantity * p.pricing.effective_list.default), 3) AS usd_list,
  min(u.usage_start_time) AS first_usage
FROM system.billing.usage u
LEFT JOIN system.billing.list_prices p
  ON u.sku_name = p.sku_name
 AND u.cloud = p.cloud
 AND u.usage_unit = p.usage_unit
 AND u.usage_start_time >= p.price_start_time
 AND (p.price_end_time IS NULL OR u.usage_start_time < p.price_end_time)
WHERE u.usage_date >= '2026-12-09'
  AND u.usage_metadata.job_id IN ('431388822079704', '473590091722788', '620784111251155', '837780312563760')
GROUP BY ALL
ORDER BY first_usage;
