-- Read-only replica of a doctor's confirmed week: its free slots (UTC, with their ids). One row per
-- doctor and week. The whole week is replaced by the outbox event horario_semana.confirmada, and
-- removed by horario_semana.retirada; the version guards against a stale event. The slots carry no
-- patient data: a reservation shows in the appointments, not here. Idempotent.

CREATE TABLE IF NOT EXISTS replica.horarios_semana (
  medico_id uuid NOT NULL,
  semana date NOT NULL,
  confirmado_en timestamptz NOT NULL,
  horarios jsonb NOT NULL,
  version bigint NOT NULL,
  PRIMARY KEY (medico_id, semana)
);

ALTER TABLE replica.horarios_semana ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON replica.horarios_semana TO replica_writer;
GRANT SELECT ON replica.horarios_semana TO replica_reader;

DROP POLICY IF EXISTS writer_all ON replica.horarios_semana;
CREATE POLICY writer_all ON replica.horarios_semana
  FOR ALL TO replica_writer USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS reader_all ON replica.horarios_semana;
CREATE POLICY reader_all ON replica.horarios_semana
  FOR SELECT TO replica_reader USING (true);
