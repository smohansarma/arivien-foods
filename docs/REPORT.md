# Arivien Foods integration test
2026-12-31T00:51:13+0530

| Scenario | Passed | Expected |
|---|---:|---:|
| successful_lifecycle | 300 | 300 |
| cancel_before_confirm | 50 | 50 |
| cancel_after_confirm | 40 | 40 |
| insufficient_inventory | 40 | 40 |
| invalid_order_or_transition | 30 | 30 |
| duplicate_idempotency | 20 | 20 |
| integration_failure_recovery | 20 | 20 |

Reconciliation issues: 0
Stock mismatches: 0
Benchmark request errors: 0
The benchmark covers reads and invalid submissions, not concurrent purchases.

Result: PASS
