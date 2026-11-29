-- =====================================================================
-- Sedes get optional coordinates (latitud, longitud) so the public map can place them. Both are
-- nullable: sedes created before this migration keep no coordinates and are simply not placed.
-- The check keeps the pair consistent: either both are set and in range, or both are null.
-- Idempotent.
-- =====================================================================

IF COL_LENGTH(N'sedes', N'latitud') IS NULL
  ALTER TABLE [sedes] ADD [latitud] decimal(9,6) NULL;
GO

IF COL_LENGTH(N'sedes', N'longitud') IS NULL
  ALTER TABLE [sedes] ADD [longitud] decimal(9,6) NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_sedes_coordenadas')
  ALTER TABLE [sedes] ADD CONSTRAINT [CK_sedes_coordenadas] CHECK (
    ([latitud] IS NULL AND [longitud] IS NULL)
    OR ([latitud] BETWEEN -90 AND 90 AND [longitud] BETWEEN -180 AND 180)
  );
GO
