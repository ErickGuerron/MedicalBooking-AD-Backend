-- =====================================================================
-- An agenda belongs to a doctor (consultations) or to the laboratory staff member in charge of
-- the week (sample collection, 08:00 to 12:00). Exactly one owner is set. Idempotent.
-- =====================================================================

IF COL_LENGTH(N'agendas', N'laboratorista_id') IS NULL
  ALTER TABLE [agendas] ADD [laboratorista_id] uniqueidentifier NULL;
GO

IF EXISTS (
  SELECT 1 FROM sys.columns
  WHERE object_id = OBJECT_ID(N'agendas') AND name = N'medico_id' AND is_nullable = 0
)
  ALTER TABLE [agendas] ALTER COLUMN [medico_id] uniqueidentifier NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.foreign_keys WHERE name = N'FK_agendas_laboratorista')
  ALTER TABLE [agendas] ADD CONSTRAINT [FK_agendas_laboratorista]
    FOREIGN KEY ([laboratorista_id]) REFERENCES [usuarios] ([id]);
GO

IF NOT EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_agendas_un_responsable')
  ALTER TABLE [agendas] ADD CONSTRAINT [CK_agendas_un_responsable] CHECK (
    ([medico_id] IS NOT NULL AND [laboratorista_id] IS NULL)
    OR ([medico_id] IS NULL AND [laboratorista_id] IS NOT NULL)
  );
GO
