CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS tenants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug text UNIQUE NOT NULL,
    name text NOT NULL,
    base_currency char(3) NOT NULL DEFAULT 'HKD',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fx_rates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    currency char(3) NOT NULL,
    rate_to_base numeric(18, 8) NOT NULL,
    source text NOT NULL,
    source_date date NOT NULL,
    UNIQUE (tenant_id, currency, source_date)
);

CREATE TABLE IF NOT EXISTS source_files (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    filename text NOT NULL,
    source_kind text NOT NULL,
    content_sha256 text NOT NULL,
    byte_size integer NOT NULL,
    status text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, content_sha256)
);

CREATE TABLE IF NOT EXISTS events (
    id bigserial PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    event_type text NOT NULL,
    aggregate_type text NOT NULL,
    aggregate_id text NOT NULL,
    payload jsonb NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION forbid_event_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'events are append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS events_no_update ON events;
CREATE TRIGGER events_no_update
    BEFORE UPDATE OR DELETE ON events
    FOR EACH ROW EXECUTE FUNCTION forbid_event_mutation();

CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    status text NOT NULL,
    state jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS proposals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    run_id uuid NOT NULL REFERENCES reconciliation_runs(id),
    source_file_id uuid REFERENCES source_files(id),
    source_kind text NOT NULL DEFAULT 'generic',
    source_row_key text NOT NULL,
    occurred_at timestamptz NOT NULL,
    merchant_raw text NOT NULL,
    merchant_normalized text NOT NULL,
    description text NOT NULL,
    amount numeric(18, 4) NOT NULL,
    currency char(3) NOT NULL,
    fx_rate numeric(18, 8) NOT NULL,
    fx_source text NOT NULL,
    fx_source_date date NOT NULL,
    amount_base numeric(18, 4) NOT NULL,
    category text NOT NULL,
    account text NOT NULL,
    direction text NOT NULL,
    classification text NOT NULL,
    classification_reason text NOT NULL,
    confidence numeric(5, 4) NOT NULL,
    citation text NOT NULL,
    extractor text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    matched_proposal_id uuid,
    flags jsonb NOT NULL DEFAULT '[]'::jsonb,
    rag_note text,
    raw jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, source_file_id, source_row_key)
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    proposal_id uuid NOT NULL REFERENCES proposals(id),
    version integer NOT NULL DEFAULT 1,
    occurred_at timestamptz NOT NULL,
    merchant_normalized text NOT NULL,
    description text NOT NULL,
    amount numeric(18, 4) NOT NULL,
    currency char(3) NOT NULL,
    fx_rate numeric(18, 8) NOT NULL,
    fx_source text NOT NULL,
    fx_source_date date NOT NULL,
    amount_base numeric(18, 4) NOT NULL,
    category text NOT NULL,
    account text NOT NULL,
    classification text NOT NULL,
    include_in_expenses boolean NOT NULL,
    citation text NOT NULL,
    confidence numeric(5, 4) NOT NULL,
    idempotency_key text NOT NULL,
    status text NOT NULL DEFAULT 'approved',
    posted_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS receipts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    source_file_id uuid REFERENCES source_files(id),
    proposal_id uuid REFERENCES proposals(id),
    merchant text NOT NULL,
    occurred_at timestamptz NOT NULL,
    amount numeric(18, 4) NOT NULL,
    currency char(3) NOT NULL,
    citation text NOT NULL,
    confidence numeric(5, 4) NOT NULL,
    status text NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS anomalies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    proposal_id uuid REFERENCES proposals(id),
    kind text NOT NULL,
    detail jsonb NOT NULL,
    status text NOT NULL DEFAULT 'open',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS corrections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    ledger_entry_id uuid NOT NULL REFERENCES ledger_entries(id),
    reason text NOT NULL,
    before_state jsonb NOT NULL,
    after_state jsonb NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log (
    id bigserial PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    action text NOT NULL,
    entity_type text NOT NULL,
    entity_id text NOT NULL,
    actor text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS merchant_notes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    merchant_normalized text NOT NULL,
    note text NOT NULL,
    embedding real[],
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS monthly_reports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    year integer NOT NULL,
    month integer NOT NULL,
    body jsonb NOT NULL,
    markdown text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS allocation_targets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    asset_class text NOT NULL,
    target_weight numeric(8, 6) NOT NULL,
    UNIQUE (tenant_id, asset_class)
);

CREATE TABLE IF NOT EXISTS wealth_proposals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    source_file_id uuid REFERENCES source_files(id),
    as_of date NOT NULL,
    account text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    payload jsonb NOT NULL,
    citation text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    proposal_id uuid REFERENCES wealth_proposals(id),
    as_of date NOT NULL,
    account text NOT NULL,
    market_value_base numeric(18, 4) NOT NULL,
    cost_basis_base numeric(18, 4) NOT NULL,
    cash_base numeric(18, 4) NOT NULL,
    realized_pnl_base numeric(18, 4) NOT NULL,
    unrealized_pnl_base numeric(18, 4) NOT NULL,
    currency char(3) NOT NULL DEFAULT 'HKD',
    status text NOT NULL DEFAULT 'approved',
    citation text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, account, as_of)
);

CREATE TABLE IF NOT EXISTS holdings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    snapshot_id uuid NOT NULL REFERENCES portfolio_snapshots(id),
    symbol text NOT NULL,
    name text NOT NULL,
    asset_class text NOT NULL,
    quantity numeric(18, 6) NOT NULL,
    price numeric(18, 6) NOT NULL,
    cost_price numeric(18, 6) NOT NULL,
    currency char(3) NOT NULL,
    fx_rate numeric(18, 8) NOT NULL,
    fx_source text NOT NULL,
    fx_source_date date NOT NULL,
    market_value_base numeric(18, 4) NOT NULL,
    cost_basis_base numeric(18, 4) NOT NULL,
    citation text NOT NULL
);

CREATE TABLE IF NOT EXISTS investment_activity (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    snapshot_id uuid NOT NULL REFERENCES portfolio_snapshots(id),
    occurred_on date NOT NULL,
    kind text NOT NULL,
    symbol text NOT NULL,
    quantity numeric(18, 6) NOT NULL DEFAULT 0,
    price numeric(18, 6) NOT NULL DEFAULT 0,
    amount numeric(18, 4) NOT NULL,
    currency char(3) NOT NULL,
    fee numeric(18, 4) NOT NULL DEFAULT 0,
    amount_base numeric(18, 4) NOT NULL,
    citation text NOT NULL
);

CREATE TABLE IF NOT EXISTS wealth_reports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    as_of date NOT NULL,
    body jsonb NOT NULL,
    markdown text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS yearly_targets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    year integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('expense', 'wealth')),
    amount_base numeric(18, 4) NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, year, kind)
);

CREATE INDEX IF NOT EXISTS proposals_tenant_status_idx ON proposals (tenant_id, status);
CREATE INDEX IF NOT EXISTS ledger_tenant_occurred_idx ON ledger_entries (tenant_id, occurred_at);
CREATE INDEX IF NOT EXISTS audit_tenant_created_idx ON audit_log (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS wealth_proposals_tenant_status_idx ON wealth_proposals (tenant_id, status);
CREATE INDEX IF NOT EXISTS snapshots_tenant_asof_idx ON portfolio_snapshots (tenant_id, as_of);
