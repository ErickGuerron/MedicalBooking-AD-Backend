# Draft: lipid references (NCEP ATP III)

Status: **DRAFT, not loaded, not validated.** These files are not part of `knowledge/bundle`
and are not in its manifest. Nothing here may be inserted as `VALIDADA` by the team.

Pending before loading:

1. A physician validator reviews every row and confirms, or corrects, the values and the guide.
2. Confirm the publication identifier of the source (NIH publication number and exact date are
   left `null` on purpose until verified against the primary PDF).
3. Confirm the day convention for `edad_min_dias` used by the classifier (`20 years = 7300 days`
   assumes 365 days per year, as the existing `18 years = 6570` rows do).
4. Confirm the boundary: `referencia_max = 199` means values above 199 are `ALTO`, so a value of
   199.5 would also be `ALTO`. The guide uses `<200`. Same for triglycerides (`149` vs `<150`).
5. Decide how the borderline band (200-239 total cholesterol, 150-199 triglycerides) is shown.
   A single min/max range cannot express three bands; this needs a model decision.
6. `tipo_muestra` is `null` for cholesterol because the guide applies to serum or plasma. The
   system has no value for "suero o plasma" yet.

Files:

- `fuentes.jsonl`: the source record (NCEP ATP III).
- `analitos.jsonl`: LOINC codes to set on the existing analytes (2093-3 and 2571-8). This is an
  update, not an insert.
- `referencias.jsonl`: the draft references, by age band:
  - 6 to 9 years (2190 to 3649 days): cholesterol `<170`, triglycerides `<75`.
  - 10 to 19 years (3650 to 7299 days): cholesterol `<170`, triglycerides `<90`.
  - 20 years and older (7300+ days): cholesterol `<200`, triglycerides `<150`.
  Children and adolescents come from NHLBI 2011 (ages 2 to 19); adults from ATP III. Ages 18
  and 19 are covered by the pediatric source, so there is no gap at the adult boundary.
  Ages 0 to 5 have no rows yet (out of scope for now). Triglycerides require fasting (`AYUNO`),
  which the portal only sends after the sample-context capture is built.

Additional pending checks for the pediatric rows:

7. The pediatric triglyceride cutoffs (`<75` for 6 to 9, `<90` for 10 to 19) come from a secondary
   table. Confirm them against the NHLBI 2011 primary PDF before validation.
8. Cholesterol pediatric cutoff is `<170` (acceptable), taken from NHLBI 2011 and confirmed by
   several secondary sources. Confirm against the primary PDF too.

Sources: NHLBI ATP III full report and quick reference card (adult cutoffs: total cholesterol
desirable <200, borderline 200-239, high >=240 mg/dL; triglycerides normal <150, borderline
150-199, high 200-499 mg/dL, measured fasting). LOINC 2093-3 and 2571-8 from loinc.org.
