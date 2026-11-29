-- The place of each replicated appointment: its consultorio and that consultorio's sede. The
-- directory sync sets it (the place belongs to the agenda, not to the event), so an appointment
-- keeps its place when its events arrive. Nullable: appointments are placed by the next sync.
-- Idempotent.

ALTER TABLE replica.citas
  ADD COLUMN IF NOT EXISTS consultorio_id uuid NULL,
  ADD COLUMN IF NOT EXISTS consultorio_nombre varchar(80) NULL,
  ADD COLUMN IF NOT EXISTS sede_id uuid NULL,
  ADD COLUMN IF NOT EXISTS sede_nombre varchar(150) NULL;
