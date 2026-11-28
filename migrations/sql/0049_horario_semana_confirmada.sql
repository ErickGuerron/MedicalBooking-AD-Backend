-- =====================================================================
-- A doctor's week of hours becomes confirmed when the administrator generates its slots. The
-- confirmation is per week, so a change to the doctor's hours (which only affects a future week)
-- removes it for that week only: the week must be generated again. Idempotent.
-- =====================================================================

IF OBJECT_ID(N'[horarios_semana_confirmada]', N'U') IS NULL
BEGIN
  CREATE TABLE [horarios_semana_confirmada] (
    [medico_id] uniqueidentifier NOT NULL,
    [semana] date NOT NULL,
    [confirmado_en] datetime2 NOT NULL CONSTRAINT [DF_horarios_semana_confirmada] DEFAULT SYSUTCDATETIME(),
    CONSTRAINT [PK_horarios_semana_confirmada] PRIMARY KEY ([medico_id], [semana]),
    CONSTRAINT [FK_horarios_semana_confirmada_medico] FOREIGN KEY ([medico_id]) REFERENCES [medicos] ([id])
  )
END
GO
