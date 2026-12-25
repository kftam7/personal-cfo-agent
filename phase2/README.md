# Phase 2

Wealth tracking for approved brokerage snapshots.

Open Wealth, load the October baseline, then load the November brokerage sample or upload wealth statement PDFs, and approve each card. The wealth report combines the latest approved snapshot from each account and shows market value, cost basis, returns, allocation drift, and three scenario paths.

Recognized PDFs are HSBC integrated-account statements, Bright Smart monthly statements, Binance account statements, Futu securities monthly statements, and Futu crypto monthly statements. HSBC equities are stored as the statement total when the PDF does not list each stock. Mortgage and credit-card balances stay out of market value.

A brokerage CSV uses these columns:

`row_type, as_of, account, symbol, name, asset_class, side, quantity, price, cost_price, amount, currency, fee`

`row_type` is one of `holding`, `cash`, `trade`, `dividend`, `fee`, `deposit`, or `withdrawal`. Currencies are HKD, CNY, USD, and JPY. The sample files are in `samples/wealth/`.

All performance math uses `Decimal`. Scenario notes are observations from the approved snapshot and the stated assumptions.
