-- =====================================================================
-- Lipid references as DRAFTS (NCEP ATP III 2001 for adults; NHLBI 2011 for children and
-- adolescents 6 to 19). Every reference is BORRADOR: a physician validator must approve each one
-- before it applies. Nothing here is VALIDADA. Idempotent: sources by codigo, references by their
-- natural key (analito, fuente, age band, context), LOINC only while still empty.
-- =====================================================================

IF (SELECT COUNT(*) FROM [conocimiento_analitos] WHERE [nombre] = N'Colesterol total') <> 1
  RAISERROR (N'Expected exactly one analito named Colesterol total', 16, 1);
GO

IF (SELECT COUNT(*) FROM [conocimiento_analitos] WHERE [nombre] = N'Triglicéridos') <> 1
  RAISERROR (N'Expected exactly one analito named Triglicéridos', 16, 1);
GO

UPDATE [conocimiento_analitos]
   SET [codigo_loinc] = '2093-3', [actualizado_en] = SYSUTCDATETIME()
 WHERE [nombre] = N'Colesterol total' AND [codigo_loinc] IS NULL;
GO

UPDATE [conocimiento_analitos]
   SET [codigo_loinc] = '2571-8', [actualizado_en] = SYSUTCDATETIME()
 WHERE [nombre] = N'Triglicéridos' AND [codigo_loinc] IS NULL;
GO

IF NOT EXISTS (SELECT 1 FROM [conocimiento_fuentes] WHERE [codigo] = 'FUENTE-NCEP-ATP3-2001')
  INSERT INTO [conocimiento_fuentes] ([id], [codigo], [nombre], [organizacion], [url],
                                      [identificador_publicacion], [version_publicacion],
                                      [fecha_publicacion], [fecha_consulta], [licencia], [vigente])
  VALUES (NEWID(), 'FUENTE-NCEP-ATP3-2001',
          N'NCEP ATP III: Detection, Evaluation, and Treatment of High Blood Cholesterol in Adults',
          N'National Cholesterol Education Program (NHLBI)',
          N'https://www.nhlbi.nih.gov/files/docs/guidelines/atglance.pdf',
          NULL, N'2001', NULL, '2026-11-29T00:00:00', NULL, 1);
GO

IF NOT EXISTS (SELECT 1 FROM [conocimiento_fuentes] WHERE [codigo] = 'FUENTE-NHLBI-PEDS-2011')
  INSERT INTO [conocimiento_fuentes] ([id], [codigo], [nombre], [organizacion], [url],
                                      [identificador_publicacion], [version_publicacion],
                                      [fecha_publicacion], [fecha_consulta], [licencia], [vigente])
  VALUES (NEWID(), 'FUENTE-NHLBI-PEDS-2011',
          N'Expert Panel on Integrated Guidelines for Cardiovascular Health and Risk Reduction in Children and Adolescents',
          N'National Heart, Lung, and Blood Institute',
          N'https://www.nhlbi.nih.gov/files/docs/guidelines/peds_guidelines_full.pdf',
          NULL, N'2011', NULL, '2026-11-29T00:00:00', NULL, 1);
GO

INSERT INTO [conocimiento_referencias] ([id], [analito_id], [fuente_id], [version], [unidad],
                                        [sexo_aplicable], [edad_min_dias], [edad_max_dias],
                                        [tipo_muestra], [metodo_analitico], [contexto],
                                        [referencia_min], [referencia_max], [valor_texto_esperado],
                                        [fecha_inicio], [fecha_fin], [estado])
SELECT NEWID(), a.[id], f.[id], 1, N'mg/dL',
       NULL, v.[edad_min], v.[edad_max],
       NULL, NULL, v.[contexto],
       NULL, v.[maximo], NULL,
       '2026-11-29', NULL, 'BORRADOR'
FROM (VALUES
  ('2093-3', 'FUENTE-NHLBI-PEDS-2011', 2190, 7299, CAST(NULL AS varchar(100)), CAST(169 AS decimal(18, 6))),
  ('2093-3', 'FUENTE-NCEP-ATP3-2001',  7300, NULL, CAST(NULL AS varchar(100)), CAST(199 AS decimal(18, 6))),
  ('2571-8', 'FUENTE-NHLBI-PEDS-2011', 2190, 3649, 'AYUNO',                     CAST(74 AS decimal(18, 6))),
  ('2571-8', 'FUENTE-NHLBI-PEDS-2011', 3650, 7299, 'AYUNO',                     CAST(89 AS decimal(18, 6))),
  ('2571-8', 'FUENTE-NCEP-ATP3-2001',  7300, NULL, 'AYUNO',                     CAST(149 AS decimal(18, 6)))
) AS v ([codigo_loinc], [fuente], [edad_min], [edad_max], [contexto], [maximo])
JOIN [conocimiento_analitos] a ON a.[codigo_loinc] = v.[codigo_loinc]
JOIN [conocimiento_fuentes] f ON f.[codigo] = v.[fuente]
WHERE NOT EXISTS (
  SELECT 1 FROM [conocimiento_referencias] r
  WHERE r.[analito_id] = a.[id]
    AND r.[fuente_id] = f.[id]
    AND r.[version] = 1
    AND ISNULL(r.[edad_min_dias], -1) = ISNULL(v.[edad_min], -1)
    AND ISNULL(r.[edad_max_dias], -1) = ISNULL(v.[edad_max], -1)
    AND ISNULL(r.[contexto], N'') = ISNULL(v.[contexto], N'')
);
GO
