# Dataset Imports

From a project's Data view, select a form and choose **Import Data** or
**Template**. Templates are specific to the current form definition. The Excel
template contains Data, Fields, Choices, and Import Notes sheets; only Data is
read during upload.

## Workflow

1. Upload UTF-8 CSV (comma, semicolon, or tab delimited) or Excel `.xlsx`.
2. Map dataset columns to the target form's fields. Repeated headers remain
   separate columns and are never guessed when ambiguous.
3. Choose Add New, Update Matches Only, or Add or Update. Updates require an
   explicit matching field and value; ambiguous or duplicate matches are errors.
4. Validate and preview the proposed actions. All row errors must be corrected.
5. Confirm the validated batch. Confirmation revalidates the file and current
   data. The whole import is transactional and repeated confirmation is a no-op.

Unmapped fields are retained on updates. Calculations, relevance, constraints,
required fields, and cascading choices use the existing web-form validation
service. Option codes or unambiguous translated labels are accepted; labels are
resolved within their parent filter. Multiple choices accept JSON arrays or
semicolon-separated values. Dates use ISO format or the explicitly selected
source date format. Number/date fields can optionally treat NA/N/A/NULL as empty.

## Identifiers and Parent Records

- `_source_id`: optional external key for the imported submission, retained in
  the import audit. Existing source IDs cannot silently be reassigned.
- `_match_key`: value of the selected match field. A mapped form field can supply
  its own matching value, or `_source_id` can supply Imported Source ID matching.
- `_parent_id`: an existing parent submission UUID or source ID from an earlier
  completed import. The parent must belong to the same project and a directly
  related parent form. Import parents before children.

An upload targets one form. A dataset mixing owner, farm, and animal attributes
may require separate imports and explicit parent links. Unmapped source columns
are not added to the form definition or stored as arbitrary answers.

## Limits and Access

- Maximum file size: 5 MB; maximum rows: 5,000; maximum columns: 200.
- Excel formulas are rejected; paste their values before uploading. `.xls`
  files are not accepted. Files/images cannot be imported from spreadsheet paths.
- Project membership plus `projects.add_formdata` is required for creates;
  `projects.change_formdata` is required for updates. Add or Update requires both.
- Uploads are private database records scoped to their owner and form. Nothing
  is published in MEDIA_ROOT. Unconfirmed batches expire after 24 hours.
- Source rows are removed after confirmation; audit counts and source-to-UUID
  mappings remain. Discard removes unconfirmed uploads.
- Existing workflow/submission hooks run for created records only after the
  complete transaction succeeds. Updates use the existing web-edit audit path.

## Deployment

Generate and apply the projects migration before using this feature:

```sh
python manage.py makemigrations projects
python manage.py migrate
```

The local migration is `0008_form_data_import_batch`; it creates only the
import-batch/audit table. Existing submission tables are unchanged. This
repository ignores migration files and generates them during deployment in
`entrypoint.sh`. Do not distribute this migration without its existing migration
ancestors. Deployments which manage migration files separately must include the
new migration in that process.

Schedule `python manage.py purge_dataset_imports` daily to remove expired,
unconfirmed uploads. Completed audit records are not removed by that command.
