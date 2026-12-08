# Dataset Imports

From a project's Data page, use a form's upload icon to open **Import Data**.
Templates can be downloaded there or from the Data view's **Template** link.
Templates are specific to the current form definition. The Excel
template contains Data, Fields, Choices, and Import Notes sheets; only Data is
read during upload.

Templates start with Submission UUID (`_uuid`), followed by Parent UUID
(`_parent_id`) for child forms only, then the editable form fields. Source ID
and Matching value are advanced optional columns: add `_source_id` or
`_match_key` manually if needed. Root templates omit the parent column so blank
parent cells do not accidentally trigger parent-link validation.

Excel templates use styled headers, fixed identifier/heading panes, filters,
text formatting for identifiers, and readable reference sheets. The Fields
sheet describes each field, its hints and form rules, and why calculated/file
fields are omitted from Data. Single-choice fields have nonblocking code
dropdowns referencing Choices; they list all choices, not cascading subsets.
Multiple selections use semicolon-separated codes or JSON arrays. Import Notes
explains parent linkage, advanced columns and file limits. No example records
are included, and row 1 always remains the importable schema header.

View Data, Fill Form and Import Data are labeled text actions on Data pages, including
child forms. The Forms table retains only form-management actions. An import
opened with a parent record's `parent_id` keeps that parent with the upload.
That parent is used automatically when the dataset has no parent column. Preview,
confirmation, another upload and return-to-data links retain that context.
A mapped parent column takes precedence and allows rows for multiple parents,
including when the import was opened from one parent's detail page. Matching
updates are scoped to each row's parent.

## Workflow

The import screen has two sections: Dataset preview and Column mapping. Form
fields, Submission UUID and Parent UUID remain visible. Source ID and Matching
value are available in the collapsed Advanced options section, alongside date
and empty-value settings. When there is no parent column, a parent supplied by
the detail page is visible but locked.
Import actions appear beside source rows after previewing, with a compact
create/update summary and confirmation button below the mapping table. Mode and
match controls sit within Column mapping. The upload area provides a custom file
picker, selected filename and drag-and-drop feedback.

1. Upload UTF-8 CSV (comma, semicolon, or tab delimited) or Excel `.xlsx`.
2. Map dataset columns to the target form's fields. Repeated headers remain
   separate columns and are never guessed when ambiguous.
3. Choose Add New, Update Matches Only, or Add or Update. Updates require an
   explicit matching field and value; ambiguous or duplicate matches are errors.
4. Browse the uploaded dataset (all columns, 20 rows per page), then preview the
   proposed creates/updates. No submissions are written during preview.
5. Confirm the previewed batch. Confirmation checks the mapping, matching keys,
   parent links and current data again. The whole import is transactional and
   repeated confirmation is a no-op.

Form-field validation is currently disabled for dataset imports only. Required
fields, constraints, relevance and cascading choice rules do not block imports
or clear supplied values. Web filling and editing still use normal validation.
Valid numbers/dates and known choice labels are converted where possible; values
that cannot be converted are kept as supplied and shown as nonblocking notices.
Calculations are attempted; unsupported calculations produce notices and retain
existing values. Unmapped fields and extra JSON answers are retained on updates.
Number/date fields can optionally treat NA/N/A/NULL as empty.

Permissions, file limits, unambiguous matching, duplicate identifiers and valid
parent relationships remain mandatory. Existing previews from before this
policy change must be previewed again before confirming. Imported data may not
pass normal web-form validation when subsequently edited.

## Identifiers and Parent Records

- `_uuid`: optional supplied submission UUID. A `UUID` column is automatically
  mapped here. Valid supplied UUIDs become `FormData.uuid` and `original_uuid`
  on creates; blank values still generate a new UUID. IDs are normalized to the
  standard hyphenated UUID representation. Duplicate/invalid UUIDs and reuse of
  existing UUIDs (including deleted records) are import issues, not form rules.
  Updates never change an existing UUID. Add or Update can match by this column
  when Submission UUID is selected.
- `_source_id`: optional external key for the imported submission, retained in
  the import audit. Existing source IDs cannot silently be reassigned. On a form
  titled Farm, `Farm ID` is suggested as a source ID. This is not the internal
  numeric database primary key and does not add fields to the form definition.
- `_match_key`: value of the selected match field. A mapped form field can supply
  its own matching value, or `_source_id` can supply Imported Source ID matching.
- `_parent_id`: an existing parent submission UUID or source ID from an earlier
  completed import. The parent must belong to the same project and a directly
  related parent form. Import parents before children.

`parent_id` and `Parent UUID` headers are recognized automatically. A header such
as `Linkage Owner UUID` is also recognized when Owner is a directly related
parent form. For linked Owner/Farm datasets, import Owner first with its UUIDs,
then import Farm with UUID, Farm ID and Linkage Owner UUID mapped to `_uuid`,
`_source_id` and `_parent_id`. A file can contain multiple parents, even when
Import Data was opened from one parent's detail page. The mapped parent column
takes precedence, and every row must contain a valid related parent identifier;
blank cells do not fall back to the opened parent. Without a parent column, the
detail-page parent is used for every row. Update matching is scoped to each row's
parent. Farm-style non-root forms require a parent even
when their workflow role is ROOT. Pending previews from the older import policy
must be previewed again before confirming.

An upload targets one form. A dataset mixing owner, farm, and animal attributes
may require separate imports and explicit parent links. Unmapped source columns
are not added to the form definition or stored as arbitrary answers.

## Browsing Submissions

Fill Form uses the same compact action styles as import, with links to View Data
and Import Data. A child form opened directly requires a parent record selected
from a single Select2 field with remote search and automatic result paging. Opening it
from a parent detail fixes the link automatically. Editing shows the existing
parent and does not change that relationship. Parent selection is checked on
the server as well as in the browser, and retained after field validation errors.

Project Data lists root and child forms. Selecting a child there displays its
submissions across all parents. A parent's detail page still shows only its own
children, with an All parents link to the complete child dataset. Clicking a
form in the sidebar opens its data; its View/Fill/Import links provide quick actions.

The Export menu offers Data only and, for forms with child relationships, With
children. Data only includes the submission UUID and Parent UUID. With children
includes prefixed columns for each related form and repeats ancestor values for
each child row, including nested descendants. Separate sibling branches produce
separate rows, not a Cartesian product. Parents without children remain as rows
with blank child columns. Deleted submissions are excluded. Exporting from a
submission detail page is limited to that submission or the selected child
dataset under it; exporting from Project Data includes the whole selected form.

Root and child form-data tables place pagination at the top-right and the
rows-per-page selector at the left (10, 25, 50, 100 or All; default 25). Search
is also in the top toolbar; the submission-count footer is hidden. Search and page size are retained
when refreshing the same form after deletion or a language change, and reset
when switching forms. Checkbox selection follows the currently filtered page.

Table cells stay on one line; wide tables scroll horizontally and long text
can be read in its hover tooltip. Lists (including serialized JSON/Python lists)
are displayed as comma-separated values. GPS and geopoint values are shown as
latitude, longitude when valid. Image fields and linked image files appear as
thumbnails that open the full image in a new tab; unavailable files fall back
to text. The Columns menu is available on both main and child tables. Choices
are remembered by form in this browser, and at least one data column stays visible.
These are display settings only and do not rewrite stored submissions.

## Removing Submissions

Users with `projects.delete_formdata` can delete one table row with its trash
action or select rows with checkboxes and choose **Delete selected**. The header
checkbox selects the current page; selections are retained across table pages
and cleared when changing forms or reloading data. Confirmation is required.
Deletion is audited soft deletion, not permanent removal. Child-table actions
are scoped to the current parent. A selection containing missing, ambiguous or
out-of-scope submissions is rejected in full, as is deletion of a parent with
remaining child submissions. Delete those children first.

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

After changing static assets, run `python manage.py collectstatic --noinput`.
The development `runserver` autoreloader watches the generated manifest and
restarts to refresh cached asset indexes. Production workers and servers using
`--noreload` must still be restarted after collection.
