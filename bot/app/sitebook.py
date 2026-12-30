"""site_database.xlsx-ই একমাত্র আসল ডাটা। বট সবসময় এই ফাইল থেকে পড়ে ও এখানেই লেখে।"""
import functools
import os
import re
import shutil
import threading
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

BOT_DIR = Path(__file__).resolve().parents[1]
SEED = BOT_DIR / "data_seed" / "site_database.xlsx"
HEADERS = {
    "code": "SITE CODE", "profile": "KEY  Profile", "board": "Keys Location on the Board",
    "lat": "LAT", "lon": "LONG", "address": "ADDERSS", "name": "SITE NAME", "thana": "THANA",
}
CELL_CODE = re.compile(r"CTG[\s_\-]*([A-Z]{0,3})[\s_\-]*(\d{1,5})", re.I)
QUERY = re.compile(
    r"(?<![A-Z0-9])(?:CTG[ \t_\-]*)?(?:([A-Z]{1,2})[ \t_\-]*)?(\d{1,5})(?![A-Z0-9])", re.I)
VARIANT_CODE = re.compile(r"_[XYZ](?=[\s_-]*\d)", re.I)
TABLE_HEADER = ("Site Code", "Key Profile", "Board Location")
_lock = threading.RLock()
_cache: tuple | None = None


def data_dir() -> Path:
    db = Path(os.getenv("DATABASE_PATH", "").strip() or "data/operation.db")
    return (db if db.is_absolute() else BOT_DIR / db).parent


def workbook_path() -> Path:
    path = data_dir() / "site_database.xlsx"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SEED, path)
    return path


def _norm(value) -> str:
    return " ".join(str(value or "").split()).lower()


def show(value) -> str:
    """Excel-এ যেমন দেখা যায় তেমন লেখা।"""
    if value is None:
        return ""
    if isinstance(value, float):
        return format(value, ".10g")
    return str(value).strip()


def _cell_text(value) -> str:
    return "" if value is None else str(value)


def _show_board(value, number_format: str) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        decimal_format = number_format.split(";", 1)[0].partition(".")[2]
        placeholders = re.match(r"[0#?]+", decimal_format)
        if placeholders:
            return f"{value:.{len(placeholders.group())}f}"
        return str(value)
    return _cell_text(value)


def compact(value: str) -> str:
    return re.sub(r"[\s_\-]", "", value or "").upper()


def _float(value):
    try:
        return float(str(value).strip().strip(","))
    except (TypeError, ValueError):
        return None


def _columns(sheet) -> dict:
    found = {_norm(c.value): c.column for c in sheet[1] if c.value is not None}
    return {key: found[_norm(title)] for key, title in HEADERS.items() if _norm(title) in found}


def _raw_cell_texts(path: Path, sheet_name: str, columns: set[int]) -> dict[tuple[int, int], str]:
    namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relationship_namespace = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {item.attrib["Id"]: item.attrib["Target"] for item in relationships}
        sheet = next(
            item for item in workbook.findall(f".//{{{namespace}}}sheet")
            if item.attrib["name"] == sheet_name
        )
        target = targets[sheet.attrib[f"{{{relationship_namespace}}}id"]]
        worksheet_path = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        shared_strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared_strings = [
                "".join(node.text or "" for node in item.iter(f"{{{namespace}}}t"))
                for item in strings.findall(f"{{{namespace}}}si")
            ]
        worksheet = ET.fromstring(archive.read(worksheet_path))
        result = {}
        for row in worksheet.findall(f".//{{{namespace}}}sheetData/{{{namespace}}}row"):
            row_number = int(row.attrib["r"])
            for cell in row.findall(f"{{{namespace}}}c"):
                reference = cell.attrib["r"]
                column_letters = re.match(r"[A-Z]+", reference).group()
                column_number = 0
                for letter in column_letters:
                    column_number = column_number * 26 + ord(letter) - ord("A") + 1
                if column_number not in columns:
                    continue
                cell_type = cell.attrib.get("t")
                if cell_type == "inlineStr":
                    value = "".join(
                        node.text or "" for node in cell.iter(f"{{{namespace}}}t")
                    )
                else:
                    value_node = cell.find(f"{{{namespace}}}v")
                    value = value_node.text if value_node is not None else ""
                    if cell_type == "s" and value:
                        value = shared_strings[int(value)]
                result[(row_number, column_number)] = value
        return result


def _main_sheet(book):
    for sheet in book.worksheets:
        cols = _columns(sheet)
        if {"code", "profile", "board", "lat", "lon", "address"} <= set(cols):
            return sheet, cols
    raise ValueError("Excel-এ SITE CODE, KEY Profile, Keys Location on the Board, LAT, LONG, ADDERSS কলাম লাগবে।")


def rows() -> list[dict]:
    global _cache
    with _lock:
        path = workbook_path()
        stamp = (str(path), path.stat().st_mtime_ns)
        if _cache and _cache[0] == stamp:
            return _cache[1]
        book = load_workbook(path, data_only=True)
        sheet, cols = _main_sheet(book)
        raw_coordinates = _raw_cell_texts(path, sheet.title, {cols["lat"], cols["lon"]})
        result = []
        for number in range(2, sheet.max_row + 1):
            raw = {k: sheet.cell(number, c).value for k, c in cols.items()}
            code = show(raw.get("code"))
            if not code:
                continue
            board_cell = sheet.cell(number, cols["board"])
            keys = [(m.group(1).upper(), int(m.group(2))) for m in CELL_CODE.finditer(code)]
            if not keys and code.isdigit():
                keys = [("", int(code))]
            result.append({
                "row": number, "code": code, "keys": keys,
                "code_text": _cell_text(raw.get("code")),
                **{k: show(raw.get(k)) for k in ("profile", "address", "name", "thana")},
                "profile_text": _cell_text(raw.get("profile")),
                "board": _show_board(raw.get("board"), board_cell.number_format),
                "lat": _float(raw.get("lat")), "lon": _float(raw.get("lon")),
                "lat_text": raw_coordinates.get((number, cols["lat"]), ""),
                "lon_text": raw_coordinates.get((number, cols["lon"]), ""),
            })
        book.close()
        _cache = (stamp, result)
        return result


def parse_queries(text: str) -> list[str]:
    found = []
    known = {compact(r["code"]) for r in rows() if not CELL_CODE.search(r["code"])}
    for part in re.split(r"[,;\n+]+", text or ""):
        if compact(part) in known:  # CTG ছাড়া অন্য কোড হুবহু লিখলে
            found.append(part.strip())
            continue
        matches = list(QUERY.finditer(part))
        items = [m.group(0).strip() for m in matches] or ([part.strip()] if part.strip() else [])
        found.extend(i for i in items if i not in found)
    return found


def search(query: str) -> list[dict]:
    data = rows()
    exact_text = [r for r in data if r["code"].casefold() == query.strip().casefold()]
    match = QUERY.search(query)
    if not match or (exact_text and not CELL_CODE.search(exact_text[0]["code"])):
        return exact_text or [
            r for r in data
            if not CELL_CODE.search(r["code"]) and compact(r["code"]) == compact(query)
        ]
    letter, number = (match.group(1) or "").upper(), int(match.group(2))
    same = [r for r in data if any(n == number for _, n in r["keys"])]
    if letter:
        if letter in {"X", "Y", "Z"} and VARIANT_CODE.search(query):
            return [
                r for r in same
                if any(n == number and (not code_letter or code_letter in {"X", "Y", "Z"})
                       for code_letter, n in r["keys"])
            ]
        return [r for r in same if (letter, number) in r["keys"]]
    return same


def _find_table_rows(text: str) -> list[tuple[str, ...]]:
    queries = parse_queries(text)
    if not queries:
        return []

    result_rows = []
    for query in queries:
        matches = search(query)
        if not matches:
            result_rows.append((query, "Not Found", "Not Found"))
            continue
        for row in matches:
            result_rows.append((row["code_text"], row["profile_text"], row["board"]))
    return result_rows


def find_table(text: str) -> str:
    result_rows = _find_table_rows(text)
    if not result_rows:
        return "Enter one or more site codes, e.g. /find CTG0518 0748."
    widths = [
        max(len(TABLE_HEADER[index]), *(len(row[index]) for row in result_rows))
        for index in range(len(TABLE_HEADER))
    ]
    lines = [
        " | ".join(value.ljust(widths[index]) for index, value in enumerate(TABLE_HEADER))
    ]
    lines.append("-+-".join("-" * width for width in widths))
    lines.extend(
        " | ".join(value.ljust(widths[index]) for index, value in enumerate(row))
        for row in result_rows
    )
    return "\n".join(lines)


def _table_fonts(size: int, bold: bool = False) -> dict[str, ImageFont.FreeTypeFont]:
    latin_paths = (
        (
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        )
        if bold
        else (
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        )
    )
    bengali_paths = (
        (
            "/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansBengaliUI-Bold.ttf",
        )
        if bold
        else (
            "/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansBengaliUI-Regular.ttf",
        )
    )

    def load_font(paths):
        for font_path in paths:
            if Path(font_path).is_file():
                return ImageFont.truetype(font_path, size)
        return None

    latin_font = load_font(latin_paths)
    if latin_font is None:
        raise FileNotFoundError("Latin table image font is unavailable.")
    return {
        "latin": latin_font,
        "bengali": load_font(bengali_paths) or latin_font,
    }


def _font_runs(value: str, fonts: dict[str, ImageFont.FreeTypeFont]):
    current_script = None
    current_text = []
    for character in value:
        script = "bengali" if "\u0980" <= character <= "\u09ff" else "latin"
        if current_script is not None and script != current_script:
            yield current_script, "".join(current_text)
            current_text = []
        current_script = script
        current_text.append(character)
    if current_text:
        yield current_script, "".join(current_text)


def _text_width(value: str, fonts, draw: ImageDraw.ImageDraw) -> float:
    return sum(
        draw.textlength(text, font=fonts[script])
        for script, text in _font_runs(value, fonts)
    )


def _draw_table_text(draw, position, value, fonts, fill):
    x, y = position
    for script, text in _font_runs(value, fonts):
        font = fonts[script]
        draw.text((x, y), text, font=font, fill=fill)
        x += draw.textlength(text, font=font)


def _wrap_cell(
    value: str,
    fonts: dict[str, ImageFont.FreeTypeFont],
    draw: ImageDraw.ImageDraw,
    width: int,
) -> list[str]:
    lines = []
    for paragraph in value.splitlines() or [""]:
        remaining = paragraph
        while _text_width(remaining, fonts, draw) > width:
            line = ""
            split_at = 0
            for index, character in enumerate(remaining, start=1):
                if _text_width(remaining[:index], fonts, draw) > width:
                    break
                line = remaining[:index]
                if character.isspace():
                    split_at = index
            if not line:
                line = remaining[0]
            if split_at:
                lines.append(remaining[:split_at])
                remaining = remaining[split_at:]
            else:
                lines.append(line)
                remaining = remaining[len(line):]
        lines.append(remaining)
    return lines


def _render_table_image(rows: list[tuple[str, ...]]) -> bytes:
    column_widths = (150, 390, 200)
    image_width = sum(column_widths) + 32
    font_size = 18
    regular_fonts = _table_fonts(font_size)
    bold_fonts = _table_fonts(font_size, bold=True)
    padding_x, padding_y = 12, 10
    line_height = 27

    sizing_image = Image.new("RGB", (image_width, 1), "white")
    sizing_draw = ImageDraw.Draw(sizing_image)
    wrapped_rows = [
        [
            _wrap_cell(value, regular_fonts, sizing_draw, width - padding_x * 2)
            for value, width in zip(row, column_widths)
        ]
        for row in rows
    ]
    header_lines = [
        _wrap_cell(value, bold_fonts, sizing_draw, width - padding_x * 2)
        for value, width in zip(TABLE_HEADER, column_widths)
    ]
    header_height = max(map(len, header_lines)) * line_height + padding_y * 2
    row_heights = [
        max(map(len, cells)) * line_height + padding_y * 2
        for cells in wrapped_rows
    ]
    image_height = header_height + sum(row_heights) + 2
    image = Image.new("RGB", (image_width, image_height), "white")
    draw = ImageDraw.Draw(image)

    x_positions = [16]
    for width in column_widths:
        x_positions.append(x_positions[-1] + width)
    y = 1
    draw.rectangle((16, y, image_width - 16, y + header_height), fill="#217346")
    for index, lines in enumerate(header_lines):
        for line_index, line in enumerate(lines):
            _draw_table_text(
                draw,
                (x_positions[index] + padding_x, y + padding_y + line_index * line_height),
                line,
                bold_fonts,
                fill="white",
            )
    y += header_height
    draw.line((16, y, image_width - 16, y), fill="#9ab6a3", width=2)

    for row_index, (cells, row_height) in enumerate(zip(wrapped_rows, row_heights)):
        draw.rectangle(
            (16, y, image_width - 16, y + row_height),
            fill="#f1f6f2" if row_index % 2 == 0 else "white",
        )
        for column_index, lines in enumerate(cells):
            fonts = bold_fonts if column_index == 0 else regular_fonts
            for line_index, line in enumerate(lines):
                _draw_table_text(
                    draw,
                    (
                        x_positions[column_index] + padding_x,
                        y + padding_y + line_index * line_height,
                    ),
                    line,
                    fonts,
                    fill="#202820",
                )
        y += row_height
        draw.line((16, y, image_width - 16, y), fill="#c5d2c8", width=1)

    for x in x_positions:
        draw.line((x, 1, x, image_height - 1), fill="#c5d2c8", width=1)

    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def find_table_images(text: str, rows_per_image: int = 25) -> list[bytes]:
    result_rows = _find_table_rows(text)
    return [
        _render_table_image(result_rows[start:start + rows_per_image])
        for start in range(0, len(result_rows), rows_per_image)
    ]


@functools.lru_cache(maxsize=1)
def _onair() -> dict:
    """আগের ON AIR ফাইলের থানা/জেলা — শুধু হুবহু কোড মিললে ব্যবহার হয়।"""
    from app.site_management_system import System
    out = {}
    for record in System().records:
        if record["sheet"] != "Sites" or record["kind"] != "master":
            continue
        data = {str(k).strip(): v for k, v in record["data"]}
        info = {"thana": data.get("Thana") or "", "district": data.get("District") or "",
                "formal": data.get("2G Site code") or ""}
        for column in ("Generic ID", "2G Site code", "4G site code"):
            if data.get(column):
                out.setdefault(compact(str(data[column])), info)
    return out


def describe(row: dict) -> dict:
    letter, number, digits = "", None, ""
    match = CELL_CODE.search(row["code"])
    if match:
        letter, digits = match.group(1).upper(), match.group(2)
    elif row["code"].isdigit():
        digits = row["code"]
    main = f"CTG{digits}" if digits else row["code"]
    extra = _onair().get(compact(row["code"])) or _onair().get(compact(main)) or {}
    formal = row["code"] if "_" in row["code"] else (extra.get("formal") or row["code"])
    return {**row, "main": main, "formal": formal,
            "thana": row["thana"] or str(extra.get("thana") or ""),
            "district": str(extra.get("district") or "")}


def _save(book) -> None:
    path = workbook_path()
    backup = path.parent / "backups"
    backup.mkdir(exist_ok=True)
    shutil.copy2(path, backup / f"site_database-{datetime.now():%Y%m%d-%H%M%S-%f}.xlsx")
    for old in sorted(backup.glob("*.xlsx"))[:-30]:
        old.unlink()
    temporary = path.with_suffix(".tmp.xlsx")
    book.save(temporary)
    temporary.replace(path)
    global _cache
    _cache = None
    sync_database()


def _column(sheet, cols, key) -> int:
    if key not in cols:
        cols[key] = sheet.max_column + 1
        sheet.cell(1, cols[key], HEADERS[key])
    return cols[key]


def _coordinates_sheet(book, code: str, lat: float, lon: float, add: bool) -> None:
    if "Sheet2" not in book.sheetnames:
        return
    sheet = book["Sheet2"]
    match = CELL_CODE.search(code)
    main = f"CTG{match.group(2)}" if match else code
    for number in range(2, sheet.max_row + 1):
        if compact(show(sheet.cell(number, 1).value)) == compact(main):
            sheet.cell(number, 2, lat)
            sheet.cell(number, 3, lon)
            return
    if add:
        sheet.append([main, lat, lon])


def _value(key: str, text: str):
    number = _float(text) if key == "board" else None
    # "1.10" যেন 1.1 হয়ে না যায়: হুবহু একই থাকলেই কেবল সংখ্যা।
    return number if number is not None and show(number) == text.strip() else text.strip()


def parse_latlong(text: str) -> tuple[float, float]:
    parts = [p for p in re.split(r"[,;\s]+", text.strip()) if p]
    if len(parts) != 2:
        raise ValueError("Lat-Long এভাবে দিন: 22.3569, 91.7832")
    lat, lon = float(parts[0]), float(parts[1])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Lat-Long সীমার বাইরে।")
    return lat, lon


def add_site(code, name, address, lat, lon, profile="", board="") -> None:
    code = code.strip().upper()
    if not CELL_CODE.search(code):
        raise ValueError("সাইট কোড CTG_X0077 বা CTG0077 এর মতো হতে হবে।")
    with _lock:
        if any(compact(r["code"]) == compact(code) for r in rows()):
            raise ValueError("এই সাইট কোড আগে থেকেই আছে; এডিট ব্যবহার করুন।")
        book = load_workbook(workbook_path())
        sheet, cols = _main_sheet(book)
        number = max((r["row"] for r in rows()), default=1) + 1
        for key, value in (("code", code), ("name", name), ("address", address), ("lat", lat),
                           ("lon", lon), ("profile", profile), ("board", _value("board", board))):
            sheet.cell(number, _column(sheet, cols, key), value if value != "" else None)
        _coordinates_sheet(book, code, lat, lon, add=True)
        _save(book)


def edit_site(number: int, expected_code: str, field: str, text: str) -> None:
    with _lock:
        book = load_workbook(workbook_path())
        sheet, cols = _main_sheet(book)
        if show(sheet.cell(number, cols["code"]).value) != expected_code:
            raise ValueError("ডাটা ইতিমধ্যে বদলে গেছে; আবার সার্চ করুন।")
        if field == "latlong":
            lat, lon = parse_latlong(text)
            sheet.cell(number, cols["lat"], lat)
            sheet.cell(number, cols["lon"], lon)
            _coordinates_sheet(book, expected_code, lat, lon, add=False)
        else:
            value = text.strip().upper() if field == "code" else _value(field, text)
            if field == "code" and not CELL_CODE.search(value):
                raise ValueError("সাইট কোড সঠিক নয়।")
            sheet.cell(number, _column(sheet, cols, field), value)
        _save(book)


def delete_site(number: int, expected_code: str) -> None:
    """একটা সারি মুছে। আগের ফাইল backups ফোল্ডারে থাকে।"""
    with _lock:
        book = load_workbook(workbook_path())
        sheet, cols = _main_sheet(book)
        if show(sheet.cell(number, cols["code"]).value) != expected_code:
            raise ValueError("ডাটা ইতিমধ্যে বদলে গেছে; আবার সার্চ করুন।")
        sheet.delete_rows(number)
        match = CELL_CODE.search(expected_code)
        main = f"CTG{match.group(2)}" if match else expected_code
        # একই সংখ্যার অন্য সাইট থাকলে Sheet2-এর Lat-Long রাখতে হবে।
        shared = any(r["row"] != number and compact(describe(r)["main"]) == compact(main)
                     for r in rows())
        if not shared and "Sheet2" in book.sheetnames:
            other = book["Sheet2"]
            for line in range(other.max_row, 1, -1):
                if compact(show(other.cell(line, 1).value)) == compact(main):
                    other.delete_rows(line)
        _save(book)


def replace_workbook(source: Path) -> int:
    with _lock:
        book = load_workbook(source)
        _main_sheet(book)
        _save(book)
        return len(rows())


def sync_database() -> None:
    """পুরনো TT/ETA কোডের SQLite টেবিল Excel থেকে নতুন করে ভরা।"""
    from app.database import connect
    data = [describe(r) for r in rows()]
    with connect() as connection:
        connection.execute("DELETE FROM sites")
        connection.execute("DELETE FROM site_keys")
        connection.executemany(
            "INSERT OR IGNORE INTO sites (site_code, site_name, address, latitude, longitude,"
            " district, thana, source_sheet) VALUES (?,?,?,?,?,?,?,'excel')",
            [(r["code"], r["name"] or r["main"], r["address"], r["lat"], r["lon"],
              r["district"], r["thana"]) for r in data])
        connection.executemany(
            "INSERT OR IGNORE INTO site_keys (site_code, key_details, board_location,"
            " source_sheet) VALUES (?,?,?,'excel')",
            [(r["code"], r["profile"], r["board"]) for r in data if r["profile"]])
