-- =====================================================================
-- Proposal only: analyte for laboratory results saved without analito_id.
-- READ-ONLY. This script never modifies data. Applying a proposal is a
-- separate, reviewed step.
--
-- Rule:
--   SUGERIDO        the test has exactly one active analyte linked AND the
--                   result unit equals that analyte's canonical unit
--                   (case and accent sensitive).
--   REVISION_MANUAL the test has several linked analytes, or the unit differs.
--   SIN_ENLACE      the test has no analyte linked in conocimiento_pruebas_analitos.
--
-- Columns used (from the backend code):
--   resultados_laboratorio(id, detalle_orden_id, analito_id, nombre_analito, unidad)
--   ordenes_laboratorio_detalle(id, tipo_prueba_id)
--   conocimiento_pruebas_analitos(tipo_prueba_id, analito_id)
--   conocimiento_analitos(id, nombre, unidad_canonica, activo)
--   conocimiento_referencias(analito_id, estado, unidad)
-- Run on the local database (sqlcmd or SSMS). Review every row before applying.
-- =====================================================================

WITH enlazados AS (
    SELECT pa.tipo_prueba_id,
           pa.analito_id,
           a.nombre,
           a.unidad_canonica,
           COUNT(*) OVER (PARTITION BY pa.tipo_prueba_id) AS total_analitos
    FROM conocimiento_pruebas_analitos pa
    JOIN conocimiento_analitos a ON a.id = pa.analito_id
    WHERE a.activo = 1
)
SELECT r.id AS resultado_id,
       r.nombre_analito,
       r.unidad,
       d.tipo_prueba_id,
       e.analito_id AS analito_propuesto,
       e.nombre AS nombre_propuesto,
       e.unidad_canonica,
       e.total_analitos,
       (SELECT COUNT(*)
          FROM conocimiento_referencias cr
         WHERE cr.analito_id = e.analito_id
           AND cr.estado = 'VALIDADA') AS referencias_validadas,
       CASE
           WHEN e.analito_id IS NULL THEN 'SIN_ENLACE'
           WHEN e.total_analitos = 1
            AND r.unidad COLLATE Latin1_General_CS_AS
                = e.unidad_canonica COLLATE Latin1_General_CS_AS THEN 'SUGERIDO'
           ELSE 'REVISION_MANUAL'
       END AS propuesta
FROM resultados_laboratorio r
JOIN ordenes_laboratorio_detalle d ON d.id = r.detalle_orden_id
LEFT JOIN enlazados e ON e.tipo_prueba_id = d.tipo_prueba_id
WHERE r.analito_id IS NULL
ORDER BY CASE
             WHEN e.analito_id IS NULL THEN 2
             WHEN e.total_analitos = 1
              AND r.unidad COLLATE Latin1_General_CS_AS
                  = e.unidad_canonica COLLATE Latin1_General_CS_AS THEN 0
             ELSE 1
         END,
         r.id;
