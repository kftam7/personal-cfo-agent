# Phase 2

Wealth tracking for approved brokerage snapshots.

Open Wealth, load the October baseline, then load the November brokerage sample and approve the card. The wealth report shows market value, cost basis, returns, allocation drift, and three scenario paths.

A brokerage CSV uses these columns:

`row_type, as_of, account, symbol, name, asset_class, side, quantity, price, cost_price, amount, currency, fee`

`row_type` is one of `holding`, `cash`, `trade`, `dividend`, `fee`, `deposit`, or `withdrawal`. Currencies are HKD, CNY, and USD. The sample files are in `samples/wealth/`.

All performance math uses `Decimal`. Scenario notes are observations from the approved snapshot and the stated assumptions.
