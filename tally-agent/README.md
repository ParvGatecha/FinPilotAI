# Tally Agent

Connector bridge for synchronizing ledgers, vouchers, GST/TDS entries, and masters between local accounting systems (e.g., Tally Prime / Tally ERP) and FinPilot AI's `integrations` backend module.

## Architectural Boundary

- Communicates exclusively with the FinPilot AI backend API over HTTPS using short-lived organization-scoped integration tokens.
- Never connects directly to the FinPilot AI database.
- Enforces idempotency keys on all voucher sync payloads.
- Maintains local queue/retry semantics for intermittent desktop connectivity (to be implemented in the Integrations phase).
