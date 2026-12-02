# Tanzania Location Summary Boundaries

Bundled unchanged geometry (JSON whitespace removed) from geoBoundaries gbOpen,
snapshot `1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc`.
Retrieved 2026-11-29. No form answers are sent to geoBoundaries.

- `tanzania-regions.geojson`: ADM1, 31 regions, represents 2019, Tanzania
  National Bureau of Statistics. CC BY 4.0.
  Metadata: https://www.geoboundaries.org/api/current/gbOpen/TZA/ADM1/
  Source: https://www.geoboundaries.org/data/snapshots/1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc/gbOpen/TZA/ADM1/geoBoundaries-TZA-ADM1_simplified.geojson
  License: https://creativecommons.org/licenses/by/4.0/
- `tanzania-districts.geojson`: ADM2, 170 districts, represents 2021, Tanzania
  National Bureau of Statistics / UN OCHA ROSA. CC BY 3.0 IGO.
  Metadata: https://www.geoboundaries.org/api/current/gbOpen/TZA/ADM2/
  Source: https://www.geoboundaries.org/data/snapshots/1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc/gbOpen/TZA/ADM2/geoBoundaries-TZA-ADM2_simplified.geojson
  License: https://creativecommons.org/licenses/by/3.0/igo/

Map values are submission counts or their share of all undeleted submissions in
the selected form, not prevalence. Missing and unmatched answers remain visible.
Labels match exact normalized names only, with council suffix normalization.
Ambiguous matches and newer councils absent from these historical boundaries are
not guessed or merged. No fuzzy matching or district-to-region inference occurs.

The reference-style dashboard ranks the same aggregated boundaries displayed on
the map. Equivalent labels for a single boundary are combined. Percentage mode
shows 95% Wilson binomial intervals for submission shares, not survey-adjusted
population estimates. Distribution mode shows mapped share, submission count,
represented locations and the highest mapped location.

Prevalence mode requires an explicit test-result field and distinct positive and
negative codes/values. An optional doubtful value is supported. It calculates
positive / (positive + negative), excludes doubtful, blank and unrecognized
results, and uses each location's own tested denominator. The pooled estimate
includes tested records with missing or unmatched locations, which are reported
separately. Zero positives with a nonzero denominator is 0%, not untested. Each
submission represents one test: repeated animals are not deduplicated and survey
weights or diagnostic sensitivity/specificity adjustments are not applied.

## Per-Form Settings

Form creation and editing expose **Enable prevalence analysis**. When enabled,
select the district/region field, test-result field, positive and negative values,
and optional doubtful value. Uploaded XLSForms are previewed without saving them;
settings are validated against the parsed file before saving. Replacing an
XLSForm revalidates the mappings. Editing settings alone does not require another
file upload. Disabling prevalence clears its saved configuration.
Uploads are limited to 10 MB, with a 40 MB expanded-size limit for `.xlsx`
archives. Pending previews are cancelled when the file changes or analysis is
disabled. Numeric test-result fields treat equivalent values such as `1` and
`1.0` as the same code; non-finite numeric values are excluded.

`FormDefinition.enable_prevalence` defaults to false. `prevalence_config` stores
the field names and values as JSON. Location Summary defaults to prevalence only
for enabled forms and uses those saved mappings; URL parameters cannot change
the result definitions. The location selector can change the report grouping
without changing the saved configuration. Configuration requires normal form
create/change permission and project access. Existing submissions are unchanged.

An optional animal/sample ID field enables deduplication: select the latest
undeleted submission per exact, whitespace-trimmed ID, ordered by submitted_at
then primary key. Older submissions and missing IDs are excluded and reported
separately. A latest doubtful result does not fall back to an older positive.

Interval method: https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm

The optional street basemap uses OpenStreetMap browser tiles with visible
attribution and normal browser caching. Only tile coordinates are requested;
submission answers/counts are not transmitted to the tile service. The street
map can be disabled through the map layer control; local boundaries and rankings
continue working without it. Respect https://operations.osmfoundation.org/policies/tiles/.

## Deployment

Generate/apply the projects migration before restarting application workers:
`python manage.py makemigrations projects` then `python manage.py migrate`.
Local migration `0009_form_prevalence_settings` adds only the two form-settings
columns; it does not rewrite definitions or submissions. This repository ignores
migration files and generates them in its Docker entrypoint; deployments managing
migrations separately must include this change and its existing ancestors.

Run `python manage.py collectstatic --noinput` after installing or updating the
map assets, then restart the application workers. With `DEBUG=False`, templates
require manifest entries for the CSS, JavaScript and GeoJSON files. Missing
entries cause HTTP 500 during page rendering, not just a missing map. The Docker
entrypoint already runs collectstatic; non-Docker deployments must run it too.
