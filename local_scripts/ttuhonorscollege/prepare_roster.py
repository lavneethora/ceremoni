"""Turn the Honors College list into a file Ceremoni can import.

    python local_scripts/ttuhonorscollege/prepare_roster.py

Runs on this computer only and uses nothing but Python itself. It never
prints a name, email or R number: problems are reported by row number, so
what it shows on screen is safe to copy to someone else.
"""

import csv
import io
import os
import re
import sys
from collections import Counter

HONORS = {
    "honors": "Honors",
    "honor": "Honors",
    "highest honors": "Highest Honors",
    "highest honor": "Highest Honors",
    "highest": "Highest Honors",
}


# The names the Honors College uses when it writes out an announcement
SHORT_COLLEGES = {
    "whitacre": "Whitacre College of Engineering",
    "talkington": "Talkington College of Visual and Performing Arts",
}


def short_college(name):
    return next((short for word, short in SHORT_COLLEGES.items() if word in name.lower()), name)


def norm(text):
    return re.sub(r"[\s_\-]+", " ", (text or "").strip().lower())


def column_kind(header):
    h = norm(header)
    if h in ("college", "college 1", "college1", "1st college", "first college", "primary college"):
        return "college"
    if h in ("college 2", "college2", "2nd college", "second college", "secondary college"):
        return "college_2"
    if "college" in h and "honor" not in h:
        return None
    if "email" in h or "e mail" in h:
        return "email"
    if h in ("r number", "rnumber", "r#", "rnum", "r num", "r no"):
        return "r_number"
    if "first" in h and "name" in h:
        return "first"
    if "last" in h and "name" in h:
        return "last"
    if "middle" in h:
        return "middle"
    if h in ("name", "full name", "student name", "student"):
        return "full"
    if h in ("major 2", "major2", "major two", "second major", "secondary major", "2nd major"):
        return "major_2"
    if h in ("major", "major 1", "major1", "major one", "first major", "primary major", "1st major"):
        return "major"
    if h in ("honors", "honors level", "honor", "distinction", "level", "honors designation"):
        return "honors"
    return None


def clean_path(raw):
    """A path as typed or dragged into the terminal."""
    path = raw.strip().strip("'\"")
    path = re.sub(r"\\(.)", r"\1", path)
    return os.path.expanduser(path)


def read_rows(path):
    if path.lower().endswith((".xlsx", ".xls", ".numbers")):
        sys.exit("Open it in Excel first: File > Save As > CSV UTF-8, then give me that file.")
    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8-sig")
    except FileNotFoundError:
        sys.exit("There is no file at that path.")
    except UnicodeDecodeError:
        sys.exit("Save it from Excel as CSV UTF-8 (not plain CSV) and try again.")
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text), dialect=dialect))


def find_header(rows):
    """The first of the top rows that has a name column. Titles above it are skipped."""
    for i, row in enumerate(rows[:6]):
        kinds = {column_kind(cell) for cell in row}
        if kinds & {"first", "last", "full"}:
            return i
    return None


def numbers(rows):
    return ", ".join(str(n) for n in rows)


def main():
    raw = sys.argv[1] if len(sys.argv) > 1 else input("Drag the CSV file here and press Enter: ")
    path = clean_path(raw)
    rows = read_rows(path)

    header_at = find_header(rows)
    if header_at is None:
        sys.exit("I could not find a header row with a name column in the first six rows.")
    header = rows[header_at]

    columns = {}
    for i, title in enumerate(header):
        kind = column_kind(title)
        if kind and kind not in columns:
            columns[kind] = i

    print("\nColumns in your file:")
    for i, title in enumerate(header):
        used = next((k for k, v in columns.items() if v == i), None)
        print(f"  {title.strip()!r:28} {'used as ' + used if used else 'ignored'}")

    if "honors" not in columns:
        sys.exit("\nNo honors column recognised. Send me the column names listed above.")
    if "full" not in columns and not {"first", "last"} <= columns.keys():
        sys.exit("\nNeed a full name column, or both first and last name.")

    out_columns = ["Name"]
    out_columns += ["Email"] if "email" in columns else []
    out_columns += ["R Number"] if "r_number" in columns else []
    out_columns += ["Honors"]
    out_columns += ["Major 1"] if "major" in columns else []
    out_columns += ["Major 2"] if "major_2" in columns else []
    out_columns += ["College 1"] if "college" in columns else []
    out_columns += ["College 2"] if "college_2" in columns else []

    output, honors_count, bad_honors = [], Counter(), {}
    no_name, no_major, no_id, seen = [], [], [], {}
    duplicates = []
    colleges, no_college, one_college = Counter(), [], []

    for number, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        if not any(cell.strip() for cell in row):
            continue

        def cell(kind):
            i = columns.get(kind)
            value = re.sub(r"\s+", " ", row[i]).strip() if i is not None and i < len(row) else ""
            return short_college(value) if kind in ("college", "college_2") else value

        name = cell("full") or " ".join(p for p in (cell("first"), cell("middle"), cell("last")) if p)
        if not name:
            no_name.append(number)
            continue

        written = cell("honors")
        key = norm(written)
        key = key[5:] if key.startswith("with ") else key
        # The College writes "With Honors from the Honors College"
        key = key.removesuffix(" from the honors college")
        honors = HONORS.get(key)
        if honors:
            honors_count[honors] += 1
        else:
            bad_honors.setdefault(written or "(blank)", []).append(number)
            honors = written

        if "major" in columns and not cell("major"):
            no_major.append(number)
        colleges.update(c for c in (cell("college"), cell("college_2")) if c)
        if "college" in columns:
            if not cell("college"):
                no_college.append(number)
            elif cell("major_2") and not cell("college_2"):
                one_college.append(number)
        if not cell("email") and not cell("r_number"):
            no_id.append(number)

        same = name.casefold()
        if same in seen:
            duplicates.append((seen[same], number))
        seen.setdefault(same, number)

        values = {
            "Name": name,
            "Email": cell("email").lower(),
            "R Number": re.sub(r"\s+", "", cell("r_number")).upper(),
            "Honors": honors,
            "Major 1": cell("major"),
            "Major 2": cell("major_2"),
            "College 1": cell("college"),
            "College 2": cell("college_2"),
        }
        output.append([values[c] for c in out_columns])

    out_path = os.path.splitext(path)[0] + "_ceremoni_import.csv"
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(out_columns)
        writer.writerows(output)

    print(f"\n{len(output)} students written.")
    for level, count in sorted(honors_count.items()):
        print(f"  {level}: {count}")

    if colleges:
        print("\nColleges, exactly as they will be spoken:")
        for college, count in sorted(colleges.items()):
            print(f"  {college!r}: {count}")

    problems = []
    if "college" not in columns:
        problems.append("No college column, so no announcement can be made.")
    if no_college:
        problems.append(f"No college, gets no announcement, rows: {numbers(no_college)}")
    if one_college:
        problems.append(f"Two majors but one college (fine if both are in it), rows: {numbers(one_college)}")
    for value, where in bad_honors.items():
        problems.append(f"Honors value {value!r} will be rejected, rows: {numbers(where)}")
    if no_name:
        problems.append(f"No name, left out, rows: {numbers(no_name)}")
    if no_major:
        problems.append(f"No major, gets no announcement, rows: {numbers(no_major)}")
    if not {"email", "r_number"} & columns.keys():
        problems.append("No email or R number column, so students can only be matched by exact name.")
    elif no_id:
        problems.append(f"No email or R number, matched by name only, rows: {numbers(no_id)}")
    for first, second in duplicates:
        problems.append(f"Rows {first} and {second} have the same name. Check them.")

    if problems:
        print("\nCheck these before importing (row numbers are the ones Excel shows):")
        for line in problems:
            print("  " + line)
    else:
        print("\nNo problems found.")

    print(f"\nImport this file:\n  {out_path}")


if __name__ == "__main__":
    main()
