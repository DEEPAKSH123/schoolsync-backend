-- Bonus: which version readers see by default, switched without downtime, with history for rollback.
CREATE TABLE dataset_activations (
    id             BIGSERIAL PRIMARY KEY,
    tenant_id      TEXT        NOT NULL,
    dataset        TEXT        NOT NULL,
    version        INTEGER     NOT NULL,
    previous_id    BIGINT      REFERENCES dataset_activations (id),
    is_current     BOOLEAN     NOT NULL DEFAULT true,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES dataset_versions (tenant_id, dataset, version)
);
CREATE UNIQUE INDEX dataset_activations_one_current ON dataset_activations (tenant_id, dataset) WHERE is_current;
