# Writing a template

A template tells scanledger what to look for in your scans and what goes into
the call list. Templates are YAML files. You edit them in the app under
**Templates**, and the app checks them before saving. Two templates ship with
scanledger:

- **Field service - plumbing/HVAC**
  (`core/sample_templates/field_service.yaml`): customer cover sheets, service
  visits, backflow tests and technician recommendations.
- **Generic client file** (`core/sample_templates/generic.yaml`): client
  details, dated documents and follow-up notes, for any kind of business.

The quickest way to start is to copy one of these and change the words.

## How extraction works

1. Each page is read with OCR (Tesseract) on your computer.
2. **File records** (`scope: file`) are filled once per scanned file, usually
   from the cover page. Example: the customer's name, phone and site.
3. **Page records** (`scope: page`, the default) are filled from every page
   whose text contains one of the record's `detect` words. Example: every
   invoice page is a service visit.
4. Values are found by their **labels**. On a page that says
   `Phone: 604-555-0142`, the label is `Phone`. The value can sit after the
   label on the same line or on the next line. In a **table**, a header row
   that names at least two of a record's fields (for example
   `Serial | Location | Result`) makes each row below it one record, read by
   column. A value written once above the table, such as the test date, goes
   on every row. Table grid lines are erased before OCR so the rows read cleanly.
5. Opportunity rules then run over the records, and the export columns are
   filled.

In Hybrid mode, pages that the rules could not read confidently are also sent
to the cloud model, which fills the same fields. That covers pages with
missing or unsure required values, and pages of no known type whose text read
poorly (often a handwritten note). The cloud is told how to write each value
(labels, field types, choices, number-only fields) and which details are your
own business's (`Settings > Own details`). Its values are cleaned the same way
as the rules' values. When the rules and the cloud read the same value,
confidence goes up. When they disagree, the cloud's value is kept but marked
*Needs check*, with both readings shown. A value a person has already
reviewed, or one typed into the file name, is never overwritten.

## Top-level keys

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | Shown in the app. |
| `description` | no | A sentence or two about what the template is for. |
| `record_types` | yes | What to find; see below. |
| `customer_name` | yes | `record_type.field` that names the customer, e.g. `customer.name`. |
| `site_address` | yes | `record_type.field` for the site, from the same record as `customer_name`. Each site becomes its own row in the call list. |
| `last_work` | no | `record_type`, `date_field` and optional `summary_field` for the most recent work. |
| `opportunities` | no | Rules that suggest a reason to call; see below. |
| `filename_pattern` | no | Regular expression with named groups (fields of the customer record) to read values from the file or folder name, e.g. `1234-56 AVE(JANE SMITH 604-555-0142)`. Generic names like `Image (2)` are skipped; a phone number anywhere in the name is also picked up. |
| `suggested_name` | no | Pattern for the suggested file name of unnamed scans. Uses `{customer}` and `{site}`. Default: `"{site} ({customer})"`. |
| `export.columns` | no | The call-list columns; see below. |
| `skip_pages` | no | Words that mark a page as not about the customer, e.g. a supplier's name or "packing slip". Such pages are left out of extraction, handwriting reading and the cloud step. |

Keys of record types and fields use lowercase letters, digits and `_`.

## Record types

```yaml
record_types:
  customer:
    label: Customer
    scope: file              # file: once per scanned file; page: per matching page
    fields: { ... }

  service_event:
    label: Service visit
    detect: [invoice, work order, service report]   # page records need detect words
    fields: { ... }

  backflow_test:
    label: Backflow assembly test
    detect: [backflow, test report]
    anchor: serial           # one record per serial found on the page
    fields: { ... }

  recommendation:
    label: Technician recommendation
    mode: sentences          # whole sentences containing a keyword, quoted word for word
    keywords: [recommend, suggest, should be replaced]
```

- `anchor`: when one page lists several items (two backflow assemblies on one
  report), name the field that starts a new item. Each match of that field
  starts a new record; the other fields are matched in order.
- `mode: sentences` records have a single field, `text`.

## Fields

```yaml
phone:
  label: Phone                       # shown in the review screen
  type: phone                        # see the table below
  labels: [phone, tel, cell, mobile] # words printed before the value on the page
  required: true                     # flagged "needs check" when missing or doubtful
  multiple: false                    # file records only: collect every labelled value
  pattern: '\b[A-Z]{2}\d{5}\b'       # optional regular expression the value must match
  choices: [pass, fail]              # type choice only
```

| Type | What it finds and how it is cleaned |
|---|---|
| `text` | Any text after the label. |
| `name` | Text after the label, tidied. |
| `phone` | Phone numbers. North American numbers are written `(604) 555-0142`. |
| `email` | Email addresses, in lower case. |
| `date` | Dates in common formats, stored as `YYYY-MM-DD`. If a date could be read two ways (`03/04/2023`), it is flagged for review. |
| `address` | A street address (number + street name). |
| `number` | A number. |
| `choice` | One of `choices`. |

Put the most specific labels first; `site address` before `address`. Quote a
label that contains `#` or `?`, e.g. `"invoice #"`.

## Opportunity rules

```yaml
opportunities:
  - id: backflow_due
    label: Backflow test due
    type: due_date                 # a test or service that recurs
    record_type: backflow_test
    date_field: test_date
    next_due_field: next_due       # optional: a printed due date wins
    interval_months: 12
    warn_days: 60                  # also list items due within 60 days

  - id: heating_service
    label: Heating / boiler service lapsed
    type: lapsed_service           # no matching work for N months
    record_type: service_event
    date_field: date
    match_keywords: [boiler, furnace, water heater]
    match_fields: [summary]
    months: 12

  - id: tech_recommendation
    label: Technician recommended work
    type: recommendation           # each recommendation sentence, quoted
    record_type: recommendation
    text_field: text
```

Each opportunity carries a reason with the page it came from, so the caller can
say *why* they are calling.

## Export columns

```yaml
export:
  columns:
    - {header: Customer, value: customer.name}
    - {header: Site address, value: site}
    - {header: Last work date, value: last_work.date}
    - {header: Backflow devices, value: "list:backflow_test.serial"}
```

| `value` | Gives |
|---|---|
| `record_type.field` | The field from that record (for file records). |
| `site` | The row's site address. |
| `last_work.date`, `last_work.summary` | The most recent work. |
| `list:record_type.field` | Every value, comma-separated. |
| `count:record_type` | How many records. |
| `latest:record_type.field` | The latest date. |
| `opportunity:rule_id` | "Yes - " and the reason, when that rule found something. |
| `opportunities:-rule_id,-other_id` | Every other opportunity's reason. |

scanledger always adds these columns after yours: Evidence (file, pages),
Needs check, Do not call, Suggested file name, Call date, Call outcome,
Follow-up date and Notes.

## Handwritten forms (optional)

If your paperwork includes a printed form that technicians fill in by hand,
scanledger can read the handwritten boxes on this computer with the free
TrOCR model. Install it once with
`pip install -r requirements-handwriting.txt` (about 2 GB, plus a 2 GB model
downloaded on first use). It is not in the Windows installer yet.

Describe each form under `forms:`:

```yaml
forms:
  - name: Service order
    match: [YourCompanyEmail]       # words that must be in the page's OCR text
    size: [1600, 1285]              # page size the positions below were measured on
    anchors: {Plumbing: [175, 58], LICENSED: [1157, 1234]}  # two printed words, far apart
    boxes:
      - {field: customer.name, box: [120, 186, 500, 213]}   # left, top, right, bottom
      - {field: service_event.summary, box: [190, 642, 1420, 685]}
      - {field: service_event.summary, box: [115, 570, 1370, 1645], lines: auto}  # free-writing area
```

- Measure on one scan turned upright and resized to `size` (any image viewer
  that shows pixel positions works). Keep the printed label out of each box.
- Scans in other sizes, shifted or turned sideways are lined up with the
  anchors automatically.
- `lines: auto` is for a large free-writing area: it is cut into its handwritten
  lines by where the ink is (printed ruled lines are ignored), and each line is read.
- When several forms match a page, the first one listed whose anchors are found is used.
- `ignore: true` on a form leaves its pages out entirely (no rules, no handwriting,
  no cloud). They are listed on the **Ignored** page with the form's name. Ignored
  forms are recognised with OCR alone, so this works without the handwriting reader;
  such a form needs no `boxes`.
- Several boxes for the same field are joined, in order (for example the
  lines of a work description). For a phone field, the first number found is used.
- Empty boxes are skipped. Every handwritten value is marked **Needs check**,
  because handwriting is often misread, especially single digits.
- A handwritten value replaces a value the rules guessed from the page text,
  but never a value from the file name or one a person has reviewed.
  Handwritten phone numbers, emails and dates that can't be read as one are dropped.
