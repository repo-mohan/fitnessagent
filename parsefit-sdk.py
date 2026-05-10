from garmin_fit_sdk import Decoder, Stream
import pandas as pd

FIT_FILE = "sampledata/01/01/168285606209_WELLNESS.fit"
OUTPUT_FILE = "output_wellness.xlsx"

stream = Stream.from_file(FIT_FILE)
decoder = Decoder(stream)
messages, errors = decoder.read()

if errors:
    print(f"Decode errors: {errors}")

def normalize_rows(records):
    """Flatten each record dict; convert list values to strings, strip tz from datetimes."""
    import datetime
    rows = []
    for rec in records:
        row = {}
        for k, v in rec.items():
            if isinstance(v, list):
                row[str(k)] = ", ".join(str(i) for i in v)
            elif isinstance(v, datetime.datetime) and v.tzinfo is not None:
                row[str(k)] = v.replace(tzinfo=None)
            else:
                row[str(k)] = v
        rows.append(row)
    return rows

with pd.ExcelWriter(OUTPUT_FILE, engine="openpyxl") as writer:
    for msg_type, records in messages.items():
        if not isinstance(records, list) or not records:
            continue

        rows = normalize_rows(records)
        df = pd.DataFrame(rows)

        # Sheet names must be ≤31 chars and can't contain certain characters
        sheet_name = str(msg_type).replace("/", "_").replace("\\", "_")[:31]

        df.to_excel(writer, sheet_name=sheet_name, index=False)

        # Auto-fit column widths
        ws = writer.sheets[sheet_name]
        for col in ws.columns:
            max_len = max((len(str(cell.value)) for cell in col if cell.value is not None), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 50)

print(f"Written {OUTPUT_FILE} with sheets: {[k for k in messages if isinstance(messages[k], list) and messages[k]]}")
