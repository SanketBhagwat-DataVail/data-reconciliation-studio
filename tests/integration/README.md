# Runner integration tests (workspace)

Run each config with the `recon-runner` job, then compare its `recon_check_result` rows against the table below. The expected values come from direct SQL against the seeded tables (`sandbox.recon_test`; seed in `spike/seed_orders.py`, 10M rows).

```
databricks bundle run recon_runner --profile target \
  --params "config_path=<bundle files>/configs/<config>.json"
```

| Check | `orders_gate` | `orders_lakebridge` | `orders_datacompy` |
|---|---|---|---|
| engine | none (gate) | lakebridge | datacompy |
| schema | ❌ 1 (`etl_load_ts` only in target) | ✅ 0 (excluded) | ✅ 0 |
| row_count | ❌ 0.14985 % | ❌ 0.0501 % (limit 0) | ✅ 0.0501 % (limit 1 %) |
| duplicate_keys_source | ❌ 10,000 | ✅ 0 | ✅ 0 |
| column_compare | skipped (duplicates) | runs | runs |
| aggregate sum(amount) by region / count(order_id) | ❌ 5 / ❌ 1 | — | — |
| missing_in_target / missing_in_source | — | 10,000 / 4,995 | 10,000 / 4,995 |
| rows_mismatched | — | 40,000 ¹ | 30,000 ² |
| column:amount / order_ts / ship_date | — | 10,000 each | 10,000 each |
| column:status | — | 10,000 | 0 (ignore_case) |
| column:customer_name | — | 0 ¹ | 0 (ignore_spaces) |
| recon_mismatch rows | 10,000 duplicate_key_source | value 40,000 + missing 14,995 | value 30,000 + missing 14,995 |
| detail_complete | — | true (below the 50k cap) | true (full_detail) |
| `customer_name` in stored values | SHA-256 | SHA-256 | SHA-256 |

¹ The true strict count is 50,000. Lakebridge never detects the 10,000 trailing-space differences in `customer_name` (spike S3).
² With case and space differences ignored and `abs_tol` 0.011 on `amount`.

`key_json` holds key values as strings for every engine, e.g. `{"order_id":"1000002"}`. NULLs are real NULLs (Lakebridge's `_null_recon_` sentinel is converted).
