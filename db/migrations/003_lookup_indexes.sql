-- Lookup indexes for idempotent ML artifact writes.
-- The artifact stores check for an existing row by (model_name, model_version, entity_key)
-- in shadow_predictions and by (model_name, model_version, dataset_version) in
-- model_evaluations before inserting; the existing indexes do not cover these
-- lookups, so each check scanned every row of the model.
-- Deliberately non-unique: existing production data is not assumed to be duplicate-free.
CREATE INDEX idx_shadow_predictions_entity
    ON shadow_predictions(model_name, model_version, entity_key);
CREATE INDEX idx_model_evaluations_dataset
    ON model_evaluations(model_name, model_version, dataset_version);
